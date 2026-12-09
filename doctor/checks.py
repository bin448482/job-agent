"""执行不修改本机状态的项目、配置、ADB 与数据库健康检查。"""

from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import os
import re
import shutil
import socket
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence

from config.settings import Settings


CheckStatus = str
Runner = Callable[..., subprocess.CompletedProcess[str]]
SchemaValidator = Callable[[Path], bool]


@dataclass(frozen=True)
class CheckResult:
    """保存一项稳定、可序列化且不含敏感值的检查结果。"""

    id: str
    status: CheckStatus
    summary: str
    remediation: str | None = None
    category: str = ""

    def to_dict(self) -> dict[str, object]:
        """转换为 JSON 友好的普通字典。"""
        return asdict(self)


@dataclass(frozen=True)
class DoctorSettings:
    """向检查和修复流程提供可从现有项目配置解析的值。"""

    project_root: Path | None = None
    minimum_python: tuple[int, int] = (3, 13)
    required_env_keys: tuple[str, ...] = ()
    adb_path: str | Path | None = None
    database_path: Path | None = None
    trace_directory: Path | None = None
    app_package: str | None = None
    ime_component: str | None = None
    ime_package: str | None = None
    schema_validator: SchemaValidator | None = None
    database_initializer: Callable[[Path], object] | None = None
    import_modules: tuple[str, ...] = (
        "doctor",
        "cli",
        "actions.device",
    )
    env_template: str = ""
    environ: Mapping[str, str] | None = None
    runner: Runner | None = None
    llm_settings: Settings = Settings()
    settings_error: str | None = None
    workflow_profile_path: Path | None = None
    workflow_prompt_directory: Path | None = None
    probe_llm: bool = False


def _result(
    check_id: str,
    status: CheckStatus,
    summary: str,
    remediation: str | None = None,
    category: str = "",
) -> CheckResult:
    """Create a consistently shaped check result."""
    return CheckResult(check_id, status, summary, remediation, category)


def _root_path(project_root: str | Path | None = None) -> Path:
    """Resolve the project root, defaulting to the checked-out package root."""
    if project_root is not None:
        return Path(project_root).expanduser().resolve()
    return Path(__file__).resolve().parent.parent


def _absolute_path(path: str | Path, project_root: Path) -> Path:
    """Resolve configured relative paths against the project root."""
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = project_root / candidate
    return candidate.resolve()


def _env_values(path: Path) -> tuple[dict[str, str], str | None]:
    """Parse the supported one-line KEY=VALUE subset without exposing values."""
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError as exc:
        return {}, type(exc).__name__
    except UnicodeError as exc:
        return {}, type(exc).__name__

    for line_number, original in enumerate(lines, start=1):
        line = original.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            return {}, f"line {line_number} has no '='"
        key, value = (part.strip() for part in line.split("=", 1))
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            return {}, f"line {line_number} has an invalid key"
        if value.startswith(("'", '"')):
            quote = value[0]
            closing = value.find(quote, 1)
            if closing < 0 or value[closing + 1 :].strip().startswith("#") is False and value[closing + 1 :].strip():
                return {}, f"line {line_number} has an invalid quoted value"
            value = value[1:closing]
        else:
            value = re.sub(r"\s+#.*$", "", value).rstrip()
        values[key] = value
    return values, None


def check_python(
    minimum_version: tuple[int, int] = (3, 13),
    *,
    version_info: Sequence[int] | None = None,
    executable: str | None = None,
) -> CheckResult:
    """Report the active Python executable and verify the project's minimum version."""
    version = tuple(version_info or sys.version_info[:2])
    shown = ".".join(str(part) for part in version[:3])
    path = executable or sys.executable
    required = ".".join(str(part) for part in minimum_version)
    if version[:2] < minimum_version:
        return _result(
            "host.python",
            "ERROR",
            f"Python {shown} at {path} is below the required {required}.",
            f"Run the project with Python {required} or newer.",
            "host",
        )
    return _result("host.python", "PASS", f"Python {shown} at {path} is supported.", category="host")


def check_cwd(
    project_root: str | Path | None = None,
    *,
    current_directory: str | Path | None = None,
) -> CheckResult:
    """Confirm the command is running from the resolved project root."""
    root = _root_path(project_root)
    current = Path(current_directory or Path.cwd()).expanduser().resolve()
    if os.path.normcase(str(root)) != os.path.normcase(str(current)):
        return _result(
            "repo.cwd",
            "ERROR",
            f"Current directory {current} does not match project root {root}.",
            f"Change directory to {root} before running doctor.",
            "repo",
        )
    return _result("repo.cwd", "PASS", f"Running from project root {root}.", category="repo")


def check_env(
    env_path: str | Path | None = None,
    required_keys: Sequence[str] = (),
    *,
    project_root: str | Path | None = None,
) -> CheckResult:
    """Check that the project's .env exists, is readable, parses, and has required keys."""
    root = _root_path(project_root)
    path = Path(env_path) if env_path is not None else root / ".env"
    if not path.is_absolute():
        path = root / path
    if not path.exists():
        return _result("config.env", "CONFIG_ERROR", f"Configuration file {path} is missing.", "Create .env and add the required configuration keys.", "config")
    if not path.is_file():
        return _result("config.env", "CONFIG_ERROR", f"Configuration path {path} is not a regular file.", "Replace the path with a readable .env file.", "config")
    if not os.access(path, os.R_OK):
        return _result("config.env", "CONFIG_ERROR", f"Configuration file {path} is not readable.", "Grant the current user read access to .env.", "config")
    values, error = _env_values(path)
    if error:
        return _result("config.env", "CONFIG_ERROR", f"Configuration file {path} cannot be parsed ({error}).", "Correct the .env syntax; values are not displayed.", "config")
    missing = sorted(set(required_keys) - values.keys())
    if missing:
        return _result("config.env", "CONFIG_ERROR", f"Configuration keys are missing: {', '.join(missing)}.", "Add the listed keys to .env without sharing their values.", "config")
    return _result("config.env", "PASS", f"Configuration file {path} is readable and valid ({len(values)} keys).", category="config")


def locate_adb(
    environ: Mapping[str, str] | None = None,
    *,
    system: str | None = None,
    home: str | Path | None = None,
) -> Path | None:
    """Find adb on PATH or in conventional Android SDK platform-tools directories."""
    env = os.environ if environ is None else environ
    for command_name in ("adb", "adb.exe"):
        located = shutil.which(command_name, path=env.get("PATH"))
        if located:
            return Path(located).resolve()
    platform = system or sys.platform
    user_home = Path(home).expanduser() if home is not None else Path.home()
    sdk_roots = [env.get("ANDROID_SDK_ROOT"), env.get("ANDROID_HOME")]
    if platform == "win32" or platform.startswith("win"):
        if env.get("LOCALAPPDATA"):
            sdk_roots.append(str(Path(env["LOCALAPPDATA"]) / "Android" / "Sdk"))
        executable_names = ("adb.exe", "adb")
    elif platform == "darwin":
        sdk_roots.append(str(user_home / "Library" / "Android" / "sdk"))
        executable_names = ("adb",)
    else:
        sdk_roots.append(str(user_home / "Android" / "Sdk"))
        executable_names = ("adb",)
    for sdk_root in filter(None, sdk_roots):
        directory = Path(sdk_root).expanduser() / "platform-tools"
        for executable_name in executable_names:
            candidate = directory / executable_name
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return candidate.resolve()
    return None


def _effective_runner(runner: Runner | None) -> Runner:
    """Return the injected command runner or the standard subprocess runner."""
    return runner or subprocess.run


def _adb_subprocess_kwargs() -> dict[str, int]:
    """Return extra adb launch arguments; suppress console windows on Windows."""
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def _resolve_adb_executable(
    adb_path: str | Path | None,
    *,
    project_root: Path,
    environ: Mapping[str, str],
) -> Path | None:
    """Resolve a configured ADB command or path relative to the selected project."""
    if adb_path is None:
        return locate_adb(environ)
    raw_candidate = str(adb_path)
    candidate = Path(raw_candidate).expanduser()
    if candidate.is_absolute():
        return candidate
    if candidate.parent != Path(".") or "/" in raw_candidate or "\\" in raw_candidate:
        return (project_root / candidate).resolve()
    located = shutil.which(str(candidate), path=environ.get("PATH"))
    if located:
        return Path(located).resolve()
    return candidate


def _execute(
    command: Sequence[str | Path],
    *,
    runner: Runner | None = None,
    environ: Mapping[str, str] | None = None,
    timeout: float = 10,
) -> tuple[subprocess.CompletedProcess[str] | None, str | None]:
    """Run an argument-vector command and translate launch failures safely."""
    try:
        completed = _effective_runner(runner)(
            [str(part) for part in command],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=None if environ is None else dict(environ),
            **_adb_subprocess_kwargs(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, type(exc).__name__
    return completed, None


def check_adb_binary(
    adb_path: str | Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    runner: Runner | None = None,
    timeout: float = 10,
) -> CheckResult:
    """Locate adb, execute its version command, and report the parsed version."""
    executable = Path(adb_path).expanduser() if adb_path is not None else locate_adb(environ)
    if executable is None or not executable.is_file():
        return _result("adb.binary", "ERROR", "ADB executable was not found.", "Install Android SDK Platform-Tools and add platform-tools to PATH.", "adb")
    completed, error = _execute((executable, "version"), runner=runner, environ=environ, timeout=timeout)
    if error:
        return _result("adb.binary", "ERROR", f"ADB could not be executed ({error}).", "Check the executable path and operating-system permissions.", "adb")
    assert completed is not None
    if completed.returncode != 0:
        return _result("adb.binary", "ERROR", f"ADB version command exited with code {completed.returncode}.", "Repair the Android SDK Platform-Tools installation.", "adb")
    output = f"{completed.stdout or ''}\n{completed.stderr or ''}"
    match = re.search(r"Android Debug Bridge version\s+([^\s]+)", output, re.IGNORECASE)
    if not match:
        return _result("adb.binary", "ERROR", "ADB version output could not be parsed.", "Verify that the selected executable is Android SDK Platform-Tools adb.", "adb")
    return _result("adb.binary", "PASS", f"ADB {match.group(1)} is available at {executable}.", category="adb")


def _server_address(environ: Mapping[str, str]) -> tuple[str, object] | tuple[None, str]:
    """Resolve supported ADB server endpoint settings without starting a server."""
    configured = environ.get("ADB_SERVER_SOCKET")
    if configured:
        if configured.startswith("tcp:"):
            endpoint = configured[4:]
            if endpoint.startswith("[") and "]:" in endpoint:
                host, port_text = endpoint[1:].split("]:", 1)
            elif ":" in endpoint:
                host, port_text = endpoint.rsplit(":", 1)
            else:
                return None, "ADB_SERVER_SOCKET must include a TCP port"
            if not host:
                return None, "ADB_SERVER_SOCKET must include a TCP host"
            try:
                port = int(port_text)
                if not 1 <= port <= 65535:
                    raise ValueError
                return "tcp", (host, port)
            except ValueError:
                return None, "ADB_SERVER_SOCKET has an invalid TCP port"
        if configured.startswith("localfilesystem:"):
            if not hasattr(socket, "AF_UNIX"):
                return None, "this platform does not support Unix-domain sockets"
            path = configured[len("localfilesystem:") :]
            if not path:
                return None, "ADB_SERVER_SOCKET must include a Unix socket path"
            return "unix", path
        if configured.startswith("localabstract:"):
            if not hasattr(socket, "AF_UNIX") or os.name == "nt":
                return None, "abstract ADB sockets are not supported by this platform"
            name = configured[len("localabstract:") :]
            if not name:
                return None, "ADB_SERVER_SOCKET must include an abstract socket name"
            return "unix", "\0" + name
        return None, "ADB_SERVER_SOCKET uses an unsupported endpoint format"
    port_text = environ.get("ANDROID_ADB_SERVER_PORT", "5037")
    try:
        port = int(port_text)
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        return None, "ANDROID_ADB_SERVER_PORT must be between 1 and 65535"
    return "tcp", ("127.0.0.1", port)


def _read_exact(connection: socket.socket, size: int) -> bytes:
    """Read a fixed number of bytes from an ADB server protocol socket."""
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = connection.recv(remaining)
        if not chunk:
            raise ConnectionError("ADB server closed the connection")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _probe_adb_server(
    address: tuple[str, object],
    connector: Callable[..., socket.socket] = socket.create_connection,
) -> bool:
    """Use the ADB host protocol to confirm an endpoint is an ADB server."""
    kind, endpoint = address
    connection: socket.socket | None = None
    try:
        if kind == "tcp":
            connection = connector(endpoint, timeout=1.0)  # type: ignore[arg-type]
        else:
            connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            connection.settimeout(1.0)
            connection.connect(str(endpoint))
        request = b"host:version"
        connection.sendall(f"{len(request):04X}".encode("ascii") + request)
        if _read_exact(connection, 4) != b"OKAY":
            return False
        length = int(_read_exact(connection, 4), 16)
        return bool(_read_exact(connection, length))
    except (OSError, ValueError, ConnectionError):
        return False
    finally:
        if connection is not None:
            connection.close()


def check_adb_server(
    adb_path: str | Path | None = None,
    *,
    binary_available: bool = True,
    environ: Mapping[str, str] | None = None,
    connector: Callable[..., socket.socket] = socket.create_connection,
) -> CheckResult:
    """Check the configured ADB server endpoint without launching adb or a server."""
    env = os.environ if environ is None else environ
    executable = Path(adb_path) if adb_path is not None else locate_adb(env)
    if not binary_available or executable is None or not executable.is_file():
        return _result("adb.server", "SKIP", "ADB server check skipped because the ADB executable is unavailable.", category="adb")
    kind, endpoint = _server_address(env)
    if kind is None:
        return _result("adb.server", "CONFIG_ERROR", f"ADB server endpoint is invalid ({endpoint}).", "Correct ADB_SERVER_SOCKET or ANDROID_ADB_SERVER_PORT.", "adb")
    if not _probe_adb_server((kind, endpoint), connector):
        return _result("adb.server", "ERROR", "The configured ADB server endpoint is not responding.", "Start the ADB server with doctor fix or inspect the configured endpoint.", "adb")
    return _result("adb.server", "PASS", "The configured ADB server endpoint is responding.", category="adb")


def _parse_device_rows(output: str) -> list[tuple[str, str]]:
    """Parse adb devices rows while keeping serials internal to the check flow."""
    rows: list[tuple[str, str]] = []
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped or stripped.lower().startswith("list of devices attached"):
            continue
        parts = stripped.split()
        if len(parts) >= 2:
            rows.append((parts[0], parts[1]))
    return rows


def _check_adb_devices_data(
    adb_path: str | Path | None,
    *,
    server_available: bool,
    runner: Runner | None = None,
    environ: Mapping[str, str] | None = None,
    timeout: float = 10,
) -> tuple[CheckResult, str | None]:
    """List ADB devices after a separate endpoint probe and retain one serial internally."""
    if not server_available:
        return _result("adb.devices", "SKIP", "Device check skipped because the ADB server is unavailable.", category="device"), None
    if adb_path is None or not Path(adb_path).is_file():
        return _result("adb.devices", "SKIP", "Device check skipped because the ADB executable is unavailable.", category="device"), None
    completed, error = _execute(
        (adb_path, "devices", "-l"), runner=runner, environ=environ, timeout=timeout
    )
    if error:
        return _result("adb.devices", "ERROR", f"ADB device listing failed ({error}).", "Check ADB and device connectivity.", "device"), None
    assert completed is not None
    if completed.returncode != 0:
        return _result("adb.devices", "ERROR", f"ADB device listing exited with code {completed.returncode}.", "Check the ADB server and connected devices.", "device"), None
    rows = _parse_device_rows(completed.stdout or "")
    usable = [serial for serial, state in rows if state == "device"]
    invalid_states = sorted({state for _, state in rows if state != "device"})
    if len(usable) == 1 and not invalid_states and len(rows) == 1:
        return _result("adb.devices", "PASS", "Exactly one usable device is connected.", category="device"), usable[0]
    if not rows:
        summary = "No ADB devices are connected."
        remedy = "Connect and authorize exactly one Android device."
    elif invalid_states:
        summary = f"ADB reported non-ready device states: {', '.join(invalid_states)}."
        remedy = "Resolve unauthorized or offline device states and connect exactly one usable device."
    elif len(usable) > 1:
        summary = f"ADB reported {len(usable)} usable devices; exactly one is required."
        remedy = "Disconnect extra devices or select one through the supported workflow."
    else:
        summary = "ADB did not report exactly one usable device."
        remedy = "Connect and authorize exactly one Android device."
    return _result("adb.devices", "ERROR", summary, remedy, "device"), None


def check_adb_devices(
    adb_path: str | Path | None = None,
    *,
    server_available: bool = False,
    runner: Runner | None = None,
    environ: Mapping[str, str] | None = None,
    timeout: float = 10,
) -> CheckResult:
    """Check for exactly one ready device without exposing its serial number."""
    result, _ = _check_adb_devices_data(
        adb_path,
        server_available=server_available,
        runner=runner,
        environ=environ,
        timeout=timeout,
    )
    return result


def check_adb_app(
    package_name: str | None,
    device_serial: str | None,
    adb_path: str | Path | None,
    *,
    runner: Runner | None = None,
    environ: Mapping[str, str] | None = None,
) -> CheckResult:
    """Read-only query whether the configured package is installed on the selected device."""
    if not package_name:
        return _result("adb.app", "CONFIG_ERROR", "The application package name is not configured.", "Set the application package in project configuration.", "device")
    if not device_serial:
        return _result("adb.app", "SKIP", "Application check skipped because there is no unique ready device.", category="device")
    if adb_path is None:
        return _result("adb.app", "SKIP", "Application check skipped because ADB is unavailable.", category="device")
    completed, error = _execute((adb_path, "-s", device_serial, "shell", "pm", "path", package_name), runner=runner, environ=environ)
    if error:
        return _result("adb.app", "ERROR", f"Application query failed ({error}).", "Check ADB connectivity and package configuration.", "device")
    assert completed is not None
    if completed.returncode == 0 and any(line.startswith("package:") for line in (completed.stdout or "").splitlines()):
        return _result("adb.app", "PASS", f"Configured application package {package_name} is installed.", category="device")
    return _result("adb.app", "ERROR", f"Configured application package {package_name} is not installed.", "Install the application through its supported workflow.", "device")


def check_adb_ime(
    expected_component: str | None,
    device_serial: str | None,
    adb_path: str | Path | None,
    *,
    keyboard_package: str | None = None,
    runner: Runner | None = None,
    environ: Mapping[str, str] | None = None,
) -> CheckResult:
    """Verify an explicit IME component or a registered package without changing the default IME."""
    if not expected_component and not keyboard_package:
        return _result("adb.ime", "CONFIG_ERROR", "The expected input-method component or package is not configured.", "Set the expected IME component or ADB keyboard package in project configuration.", "device")
    if not device_serial:
        return _result("adb.ime", "SKIP", "IME check skipped because there is no unique ready device.", category="device")
    if adb_path is None:
        return _result("adb.ime", "SKIP", "IME check skipped because ADB is unavailable.", category="device")
    if expected_component:
        completed, error = _execute((adb_path, "-s", device_serial, "shell", "settings", "get", "secure", "default_input_method"), runner=runner, environ=environ)
    else:
        completed, error = _execute((adb_path, "-s", device_serial, "shell", "ime", "list", "-a", "-s"), runner=runner, environ=environ)
    if error:
        return _result("adb.ime", "ERROR", f"Default IME query failed ({error}).", "Check ADB connectivity and the configured IME component.", "device")
    assert completed is not None
    actual = (completed.stdout or "").strip()
    if expected_component:
        if completed.returncode == 0 and actual == expected_component:
            return _result("adb.ime", "PASS", "The configured input method is the device's default IME.", category="device")
        return _result("adb.ime", "ERROR", "The device default IME does not match the configured component.", "Select the expected IME manually on the device.", "device")
    candidates = tuple(line.strip() for line in actual.splitlines() if line.strip().startswith((keyboard_package or "") + "/"))
    if completed.returncode == 0 and len(candidates) == 1:
        return _result("adb.ime", "PASS", "The configured input-method package has exactly one registered component and can be selected temporarily.", category="device")
    if completed.returncode == 0 and len(candidates) > 1:
        return _result("adb.ime", "ERROR", "The configured input-method package has multiple registered components.", "Configure an explicit IME component for deterministic input.", "device")
    return _result("adb.ime", "ERROR", "The configured input-method package is not registered on the device.", "Install the package or configure an explicit registered IME component.", "device")


def check_database_file(database_path: str | Path | None, *, project_root: str | Path | None = None) -> CheckResult:
    """Check that the configured database path points to a readable regular file."""
    if database_path is None:
        return _result("database.file", "CONFIG_ERROR", "The database path is not configured.", "Set the database path in project configuration.", "database")
    path = _absolute_path(database_path, _root_path(project_root))
    if not path.exists():
        return _result("database.file", "ERROR", f"Database file {path} does not exist.", "Run doctor fix to initialize the configured database.", "database")
    if not path.is_file():
        return _result("database.file", "ERROR", f"Database path {path} is not a regular file.", "Configure a database file path rather than a directory or special file.", "database")
    try:
        with path.open("rb") as database_file:
            database_file.read(1)
    except OSError as exc:
        return _result("database.file", "ERROR", f"Database file {path} is not readable ({type(exc).__name__}).", "Grant the current user read access to the database.", "database")
    return _result("database.file", "PASS", f"Database file {path} exists and is readable.", category="database")


def check_database_schema(
    database_path: str | Path | None,
    schema_validator: SchemaValidator | None,
    *,
    project_root: str | Path | None = None,
) -> CheckResult:
    """Validate an existing database with the initializer's shared schema check."""
    if database_path is None:
        return _result("database.schema", "CONFIG_ERROR", "The database path is not configured.", "Set the database path in project configuration.", "database")
    path = _absolute_path(database_path, _root_path(project_root))
    if not path.exists():
        return _result("database.schema", "SKIP", "Schema check skipped because the database file does not exist.", category="database")
    if schema_validator is None:
        return _result("database.schema", "CONFIG_ERROR", "No shared database schema validator is available.", "Provide the schema validator used by the database initializer.", "database")
    try:
        valid = schema_validator(path)
    except Exception as exc:  # The validator belongs to the database layer.
        return _result("database.schema", "ERROR", f"Database schema validation failed ({type(exc).__name__}).", "Inspect the database and schema initializer without rebuilding existing data.", "database")
    if not valid:
        return _result("database.schema", "ERROR", f"Database file {path} does not match the configured schema.", "Back up and inspect the database; doctor will not migrate or replace it.", "database")
    return _result("database.schema", "PASS", f"Database file {path} matches the configured schema.", category="database")


def check_database_writable(database_path: str | Path | None, *, project_root: str | Path | None = None) -> CheckResult:
    """Check existing database and parent-directory write access without probe writes."""
    if database_path is None:
        return _result("database.writable", "CONFIG_ERROR", "The database path is not configured.", "Set the database path in project configuration.", "database")
    path = _absolute_path(database_path, _root_path(project_root))
    if path.exists() and not path.is_file():
        return _result("database.writable", "ERROR", f"Database path {path} is not a regular file.", "Configure a writable database file path.", "database")
    if not path.parent.exists():
        return _result("database.writable", "SKIP", f"Write check skipped because parent directory {path.parent} does not exist.", "Run doctor fix to create the configured parent directory.", "database")
    if not path.parent.is_dir():
        return _result("database.writable", "ERROR", f"Database parent path {path.parent} is not a directory.", "Configure a valid database parent directory.", "database")
    if not os.access(path.parent, os.W_OK | os.X_OK):
        return _result("database.writable", "ERROR", f"Database parent directory {path.parent} is not writable.", "Grant the current user write and search access to the database directory.", "database")
    if path.exists() and not os.access(path, os.W_OK):
        return _result("database.writable", "ERROR", f"Database file {path} is not writable.", "Grant the current user write access to the database.", "database")
    return _result("database.writable", "PASS", f"Database and parent-directory write permissions are available for {path}.", category="database")


def check_trace_directory(trace_directory: str | Path | None, *, project_root: str | Path | None = None) -> CheckResult:
    """Check trace-directory existence, type, and write/search access without writing."""
    if trace_directory is None:
        return _result("trace.directory", "CONFIG_ERROR", "The trace directory is not configured.", "Set the trace directory in project configuration.", "trace")
    path = _absolute_path(trace_directory, _root_path(project_root))
    if not path.exists():
        return _result("trace.directory", "ERROR", f"Trace directory {path} does not exist.", "Run doctor fix to create the configured trace directory.", "trace")
    if not path.is_dir():
        return _result("trace.directory", "ERROR", f"Trace path {path} is not a directory.", "Configure a directory path for traces.", "trace")
    if not os.access(path, os.W_OK | os.X_OK):
        return _result("trace.directory", "ERROR", f"Trace directory {path} is not writable.", "Grant the current user write and search access to the trace directory.", "trace")
    return _result("trace.directory", "PASS", f"Trace directory {path} exists and is writable.", category="trace")


def check_imports(
    modules: Sequence[str] = ("doctor", "cli", "actions.device"),
    *,
    project_root: str | Path | None = None,
) -> CheckResult:
    """Import required core modules and report missing modules without leaking details."""
    root = _root_path(project_root)
    failures: list[str] = []
    for module_name in modules:
        try:
            spec = importlib.util.find_spec(module_name)
            origins = []
            if spec is not None and spec.origin not in (None, "built-in", "frozen"):
                origins.append(Path(spec.origin).resolve())
            if spec is not None and spec.submodule_search_locations:
                origins.extend(Path(location).resolve() for location in spec.submodule_search_locations)
            if spec is None or not any(origin.is_relative_to(root) for origin in origins):
                failures.append(f"{module_name} (ModuleNotFoundError)")
                continue
            importlib.import_module(module_name)
        except Exception as exc:
            failures.append(f"{module_name} ({type(exc).__name__})")
    if failures:
        return _result("smoke.imports", "ERROR", f"Core module imports failed: {', '.join(failures)}.", "Install or repair the listed project modules and rerun doctor check.", "smoke")
    return _result("smoke.imports", "PASS", f"All {len(modules)} core modules imported successfully.", category="smoke")


def check_node() -> CheckResult:
    """Report whether the optional Node.js runtime for promptfoo is available."""
    executable = shutil.which("node")
    if not executable:
        return _result("evals.node", "SKIP", "Node.js is unavailable; promptfoo evaluation is skipped.", "Install Node.js only when running the optional promptfoo evaluation.", "evals")
    return _result("evals.node", "PASS", "Node.js is available for optional promptfoo evaluation.", category="evals")


def check_promptfoo(project_root: str | Path | None = None) -> CheckResult:
    """Report whether the optional promptfoo executable is installed without invoking it."""
    executable = shutil.which("promptfoo")
    if executable:
        return _result("evals.promptfoo", "PASS", "promptfoo is available for optional evaluation.", category="evals")
    root = _root_path(project_root)
    command_names = ("promptfoo.cmd", "promptfoo.exe", "promptfoo") if os.name == "nt" else ("promptfoo",)
    if not any((root / "evals" / "promptfoo" / "node_modules" / ".bin" / name).is_file() for name in command_names):
        return _result("evals.promptfoo", "SKIP", "promptfoo is unavailable; optional evaluation is skipped.", "Install the pinned promptfoo package when running the optional evaluation.", "evals")
    return _result("evals.promptfoo", "PASS", "promptfoo is available for optional evaluation.", category="evals")


def check_llm_probe(settings: DoctorSettings) -> CheckResult:
    """Optionally send one synthetic JSON probe to the configured model endpoint."""
    if not settings.probe_llm:
        return _result("workflow.llm_probe", "SKIP", "LLM connectivity probe is disabled; no request was sent.", "Pass --probe-llm to send one synthetic probe.", "workflow")
    try:
        from pydantic import BaseModel
        from llm.client import request_json
    except (ImportError, ModuleNotFoundError):
        return _result("workflow.llm_probe", "CONFIG_ERROR", "LLM connectivity probe requires Pydantic and the shared LLM client.", "Install the project runtime requirements, then rerun with --probe-llm.", "workflow")

    class _SyntheticProbe(BaseModel):
        """Stable synthetic payload used only for connectivity verification."""

        probe: str = "doctor synthetic probe"

    result = request_json(
        settings.llm_settings,
        'Return exactly the JSON object {"probe":"doctor synthetic probe"}.',
        _SyntheticProbe(),
    )
    if result.error_code:
        return _result("workflow.llm_probe", "ERROR", f"LLM connectivity probe failed ({result.error_code}).", "Check the configured endpoint and credentials without exposing them.", "workflow")
    if not isinstance(result.value, dict) or result.value.get("probe") != "doctor synthetic probe":
        return _result("workflow.llm_probe", "ERROR", "LLM connectivity probe returned an unexpected synthetic response.", "Verify that the configured model returns the requested JSON object.", "workflow")
    return _result("workflow.llm_probe", "PASS", "LLM connectivity probe succeeded with a synthetic payload.", category="workflow")


def check_unread_workflow_preflight(settings: DoctorSettings) -> CheckResult:
    """Run the shared read-only preflight for unread HR messages without breaking doctor startup."""
    if settings.settings_error:
        return _result(
            "workflow.unread_messages",
            "CONFIG_ERROR",
            f"Project configuration could not be loaded ({settings.settings_error}); unread-messages preflight is blocked.",
            "Correct the .env file and rerun doctor check --workflow unread-messages.",
            "workflow",
        )
    try:
        version = importlib.metadata.version("pydantic")
    except importlib.metadata.PackageNotFoundError:
        return _result(
            "workflow.unread_messages",
            "CONFIG_ERROR",
            "Unread-messages preflight is blocked because Pydantic is unavailable.",
            "Install the project runtime requirements, then rerun doctor check --workflow unread-messages.",
            "workflow",
        )
    except (OSError, ValueError):
        version = "0"
    try:
        major_version = int(version.split(".", 1)[0])
    except ValueError:
        major_version = 0
    if major_version < 2:
        return _result(
            "workflow.unread_messages",
            "CONFIG_ERROR",
            "Unread-messages preflight is blocked because Pydantic v2 is required.",
            "Install the project runtime requirements, then rerun doctor check --workflow unread-messages.",
            "workflow",
        )

    root = _root_path(settings.project_root)
    profile_path = settings.workflow_profile_path or root / "llm" / "profile" / "profile.local.json"
    prompt_directory = settings.workflow_prompt_directory or root / "llm" / "prompts"
    try:
        from llm.preflight import check_llm_preflight

        result = check_llm_preflight(
            settings.llm_settings,
            profile_path,
            repo_root=root,
            prompt_dir=prompt_directory,
            env_path=root / ".env",
        )
    except ModuleNotFoundError as error:
        if error.name == "pydantic":
            return _result(
                "workflow.unread_messages",
                "CONFIG_ERROR",
                "Unread-messages preflight is blocked because Pydantic is unavailable.",
                "Install the project runtime requirements, then rerun doctor check --workflow unread-messages.",
                "workflow",
            )
        return _result(
            "workflow.unread_messages",
            "ERROR",
            "The shared unread-messages preflight could not be loaded.",
            "Repair the project installation and rerun doctor check.",
            "workflow",
        )
    if result.blocking_codes:
        return _result(
            "workflow.unread_messages",
            "CONFIG_ERROR",
            "Unread-messages preflight is blocked: " + ", ".join(result.blocking_codes) + ".",
            "Follow the listed configuration and onboarding steps, then rerun doctor check --workflow unread-messages.",
            "workflow",
        )
    if result.answerable_fact_count == 0:
        summary = "Shared unread-messages preflight passed with no answerable profile facts; questions will be deferred to the holding message and a manual todo."
    else:
        summary = f"Shared unread-messages preflight passed with {result.answerable_fact_count} answerable profile facts."
    return _result("workflow.unread_messages", "PASS", summary, category="workflow")


def exit_code_for(results: Sequence[CheckResult]) -> int:
    """Apply doctor exit-code precedence to the collected result statuses."""
    statuses = {result.status for result in results}
    if "CONFIG_ERROR" in statuses:
        return 2
    if "ERROR" in statuses:
        return 1
    return 0


def _shared_schema_validator() -> SchemaValidator | None:
    """Load the schema validator owned by the shared database initializer."""
    try:
        module = importlib.import_module("scripts.init_database")
    except Exception:
        return None
    validator = getattr(module, "validate_schema", None)
    return validator if callable(validator) else None


def run_checks(settings: DoctorSettings | None = None) -> tuple[CheckResult, ...]:
    """Run environment checks and the default unread-messages preflight despite independent failures."""
    options = settings or DoctorSettings()
    root = _root_path(options.project_root)
    environment = os.environ if options.environ is None else options.environ
    adb_path = _resolve_adb_executable(options.adb_path, project_root=root, environ=environment)
    schema_validator = options.schema_validator or _shared_schema_validator()

    python_result = check_python(options.minimum_python)
    cwd_result = check_cwd(root)
    env_result = check_env(required_keys=options.required_env_keys, project_root=root)
    adb_result = check_adb_binary(adb_path, environ=environment, runner=options.runner)
    server_result = check_adb_server(
        adb_path,
        binary_available=adb_result.status == "PASS",
        environ=environment,
    )
    devices_result, serial = _check_adb_devices_data(
        adb_path,
        server_available=server_result.status == "PASS",
        runner=options.runner,
        environ=environment,
    )
    app_result = check_adb_app(options.app_package, serial, adb_path, runner=options.runner, environ=environment)
    ime_result = check_adb_ime(options.ime_component, serial, adb_path, keyboard_package=options.ime_package, runner=options.runner, environ=environment)
    database_result = check_database_file(options.database_path, project_root=root)
    schema_result = check_database_schema(options.database_path, schema_validator, project_root=root)
    writable_result = check_database_writable(options.database_path, project_root=root)
    trace_result = check_trace_directory(options.trace_directory, project_root=root)
    imports_result = check_imports(options.import_modules, project_root=root)
    return (
        python_result,
        cwd_result,
        env_result,
        adb_result,
        server_result,
        devices_result,
        app_result,
        ime_result,
        database_result,
        schema_result,
        writable_result,
        trace_result,
        imports_result,
        check_node(),
        check_promptfoo(root),
        check_unread_workflow_preflight(options),
        check_llm_probe(options),
    )
