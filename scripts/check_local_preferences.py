"""校验本机个人偏好（独立文件与 profile.preferences）schema 与 Git 忽略/跟踪状态。

输出单行 JSON，只包含文件路径、字段路径、错误码与数量，不回显任何真实偏好值或文件正文。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

EXIT_OK = 0
EXIT_VALIDATION = 1
EXIT_ARGUMENT = 2
EXIT_GIT = 3

DEFAULT_FILE_RELATIVE = "data/preferences.json"
DEFAULT_PROFILE_RELATIVE = "llm/profile/profile.local.json"
ALLOWED_TOP_LEVEL = (
    "schema_version",
    "role_preferences",
    "reply_guidance",
    "sensitive_topics",
    "disclosure_note",
)
ALLOWED_ROLE_PREFERENCES = ("priority", "avoid", "notes")
MAX_TERM_LENGTH = 80
MAX_TEXT_LENGTH = 300
MAX_TERM_COUNT = 100
MAX_TEXT_COUNT = 20
_MAX_JSON_NESTING = 256


class _DuplicateJsonKey(ValueError):
    """标记偏好来源 JSON 中出现同名对象键。"""


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """拒绝重复对象键，与运行时 llm.client.parse_json 保持一致。"""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateJsonKey
        result[key] = value
    return result


def _reject_non_finite(_value: str) -> None:
    """拒绝 JSON 标准之外的 NaN 和 Infinity 数值。"""
    raise ValueError("non_finite_number")


def _validate_json_nesting(text: str) -> None:
    """在 JSON 解码前限制容器嵌套深度，避免平台相关的递归行为。"""
    depth = 0
    in_string = False
    escaped = False
    for character in text:
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            continue
        if character == '"':
            in_string = True
        elif character in "[{":
            depth += 1
            if depth > _MAX_JSON_NESTING:
                raise ValueError("json_nesting_too_deep")
        elif character in "]}" and depth:
            depth -= 1


def _parse_json(text: str) -> object:
    """解析 JSON 并拒绝重复键、非有限数和递归过深输入，不剥离 BOM。"""
    _validate_json_nesting(text)
    return json.loads(
        text,
        object_pairs_hook=_reject_duplicate_keys,
        parse_constant=_reject_non_finite,
    )


class ValidationFailure(Exception):
    """携带稳定错误码、字段路径、来源与退出码的校验失败。"""

    def __init__(
        self,
        code: str,
        field: str | None = None,
        message: str = "",
        exit_code: int = EXIT_VALIDATION,
        source: str | None = None,
    ) -> None:
        """记录失败信息；消息必须为静态文本，不得包含输入值。"""
        super().__init__(code)
        self.code = code
        self.field = field
        self.message = message or code
        self.exit_code = exit_code
        self.source = source


def _failure_payload(path_display: str, failure: ValidationFailure) -> dict:
    """构造不包含任何真实偏好值或文件正文的失败输出对象。"""
    error: dict[str, object] = {"code": failure.code, "message": failure.message}
    if failure.field is not None:
        error["field"] = failure.field
    payload: dict[str, object] = {"ok": False, "path": path_display, "error": error}
    if failure.source is not None:
        payload["source"] = failure.source
    return payload


def _emit(payload: dict, stream=None) -> None:
    """以单行 UTF-8 JSON 输出结果。"""
    target = stream or sys.stdout
    target.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")


def _is_int_not_bool(value: object) -> bool:
    """判断值是否为严格整数（bool 不算整数）。"""
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_string_array(
    value: object,
    field: str,
    source: str | None,
    *,
    max_length: int,
    max_items: int,
    unique: bool,
) -> int:
    """按运行时 HrPreferences 约束校验字符串数组，返回元素数量。"""
    if not isinstance(value, list):
        raise ValidationFailure("invalid_type", field, "expected an array of strings", source=source)
    if len(value) > max_items:
        raise ValidationFailure(
            "too_many_items",
            field,
            f"expected at most {max_items} items",
            source=source,
        )
    seen: set[str] = set()
    for index, item in enumerate(value):
        item_field = f"{field}[{index}]"
        if not isinstance(item, str):
            raise ValidationFailure("invalid_type", item_field, "expected a string", source=source)
        if item == "" or item.strip() == "":
            raise ValidationFailure(
                "empty_string", item_field, "expected a non-empty string", source=source
            )
        if len(item) > max_length:
            raise ValidationFailure(
                "value_too_long",
                item_field,
                f"expected at most {max_length} characters",
                source=source,
            )
        if unique:
            normalized = item.strip().casefold()
            if normalized in seen:
                raise ValidationFailure(
                    "duplicate_value", item_field, "duplicate value not allowed", source=source
                )
            seen.add(normalized)
    return len(value)


def _validate_schema(data: object, field_prefix: str = "", source: str | None = None) -> dict:
    """严格校验 schema_version=1 的偏好对象，返回不含原始值的统计信息。"""
    if not isinstance(data, dict):
        raise ValidationFailure(
            "not_an_object",
            field_prefix.rstrip(".") or None,
            "preferences value must be an object",
            source=source,
        )
    for key in data:
        if key not in ALLOWED_TOP_LEVEL:
            raise ValidationFailure(
                "unknown_field",
                f"{field_prefix}{key}",
                "unknown top-level field",
                source=source,
            )
    version_field = f"{field_prefix}schema_version"
    if "schema_version" not in data:
        raise ValidationFailure(
            "invalid_schema_version", version_field, "schema_version is required", source=source
        )
    version = data["schema_version"]
    if not _is_int_not_bool(version) or version != 1:
        raise ValidationFailure(
            "invalid_schema_version",
            version_field,
            "schema_version must be integer 1",
            source=source,
        )

    counts: dict[str, int] = {}
    if "role_preferences" in data and data["role_preferences"] is not None:
        role_preferences = data["role_preferences"]
        role_field = f"{field_prefix}role_preferences"
        if not isinstance(role_preferences, dict):
            raise ValidationFailure(
                "invalid_type", role_field, "expected an object", source=source
            )
        for key in role_preferences:
            if key not in ALLOWED_ROLE_PREFERENCES:
                raise ValidationFailure(
                    "unknown_field",
                    f"{role_field}.{key}",
                    "unknown role_preferences field",
                    source=source,
                )
        for key in ALLOWED_ROLE_PREFERENCES:
            if key in role_preferences:
                is_term = key in ("priority", "avoid")
                counts[key] = _validate_string_array(
                    role_preferences[key],
                    f"{role_field}.{key}",
                    source,
                    max_length=MAX_TERM_LENGTH if is_term else MAX_TEXT_LENGTH,
                    max_items=MAX_TERM_COUNT if is_term else MAX_TEXT_COUNT,
                    unique=is_term,
                )

    for key in ("reply_guidance", "sensitive_topics"):
        if key in data:
            is_term = key == "sensitive_topics"
            counts[key] = _validate_string_array(
                data[key],
                f"{field_prefix}{key}",
                source,
                max_length=MAX_TERM_LENGTH if is_term else MAX_TEXT_LENGTH,
                max_items=MAX_TERM_COUNT if is_term else MAX_TEXT_COUNT,
                unique=is_term,
            )

    if "disclosure_note" in data:
        note = data["disclosure_note"]
        note_field = f"{field_prefix}disclosure_note"
        if note is not None and not isinstance(note, str):
            raise ValidationFailure(
                "invalid_type",
                note_field,
                "expected a string or null",
                source=source,
            )
        if isinstance(note, str):
            if note.strip() == "":
                raise ValidationFailure(
                    "empty_string", note_field, "expected a non-empty string", source=source
                )
            if len(note) > MAX_TEXT_LENGTH:
                raise ValidationFailure(
                    "value_too_long",
                    note_field,
                    f"expected at most {MAX_TEXT_LENGTH} characters",
                    source=source,
                )
    return {"schema_version": 1, "counts": counts}


def _run_git(repo_root: Path, args: list[str]) -> subprocess.CompletedProcess:
    """在指定仓库根运行只读 Git 查询并返回进程结果。"""
    try:
        return subprocess.run(
            ["git", "-C", str(repo_root), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except (OSError, ValueError) as exc:
        raise ValidationFailure(
            "git_unavailable", None, "git executable is not available", EXIT_GIT
        ) from exc


def _relative_git_path(repo_root: Path, file_path: Path, source: str | None) -> str:
    """计算文件相对仓库根的 Git 路径，拒绝仓库外路径。"""
    try:
        resolved_root = repo_root.resolve()
        resolved_file = file_path.resolve()
        relative = os.path.relpath(resolved_file, resolved_root)
    except ValueError as exc:
        raise ValidationFailure(
            "file_outside_repository",
            None,
            "file is outside repository",
            EXIT_GIT,
            source,
        ) from exc
    if relative == ".." or relative.startswith(".." + os.sep) or os.path.isabs(relative):
        raise ValidationFailure(
            "file_outside_repository", None, "file is outside repository", EXIT_GIT, source
        )
    return relative.replace(os.sep, "/")


def _validate_git_state(repo_root: Path, file_path: Path, source: str | None) -> str:
    """确认文件位于 Git 仓库内、未被跟踪且被忽略，返回仓库相对路径。"""
    if not repo_root.is_dir():
        raise ValidationFailure(
            "repository_not_found", None, "repository root does not exist", EXIT_GIT, source
        )
    relative = _relative_git_path(repo_root, file_path, source)

    probe = _run_git(repo_root, ["rev-parse", "--is-inside-work-tree"])
    if probe.returncode != 0 or probe.stdout.strip() != "true":
        raise ValidationFailure(
            "not_a_git_repository",
            None,
            "repository root is not a git work tree",
            EXIT_GIT,
            source,
        )

    tracked = _run_git(repo_root, ["ls-files", "--error-unmatch", "--", relative])
    if tracked.returncode == 0:
        raise ValidationFailure(
            "file_tracked", None, "file must not be tracked by git", EXIT_VALIDATION, source
        )
    if tracked.returncode == 128:
        raise ValidationFailure(
            "not_a_git_repository",
            None,
            "repository root is not a git work tree",
            EXIT_GIT,
            source,
        )
    if tracked.returncode != 1:
        raise ValidationFailure(
            "git_check_failed", None, "git ls-files failed", EXIT_GIT, source
        )

    ignored = _run_git(repo_root, ["check-ignore", "-q", "--", relative])
    if ignored.returncode == 0:
        return relative
    if ignored.returncode == 1:
        raise ValidationFailure(
            "file_not_ignored", None, "file is not ignored by git", EXIT_VALIDATION, source
        )
    raise ValidationFailure(
        "git_check_failed", None, "git check-ignore failed", EXIT_GIT, source
    )


def _load_json(file_path: Path, source: str | None) -> object:
    """读取并解析 UTF-8 JSON，失败时抛出稳定错误码且不附带文件正文。"""
    try:
        raw = file_path.read_bytes()
    except FileNotFoundError as exc:
        code = "profile_not_found" if source == "profile" else "file_not_found"
        raise ValidationFailure(
            code, None, "preferences source does not exist", source=source
        ) from exc
    except IsADirectoryError as exc:
        raise ValidationFailure(
            "file_unreadable", None, "preferences source is a directory", source=source
        ) from exc
    except OSError as exc:
        raise ValidationFailure(
            "file_unreadable", None, "preferences source cannot be read", source=source
        ) from exc
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValidationFailure(
            "invalid_utf8", None, "preferences source is not valid UTF-8", source=source
        ) from exc
    try:
        return _parse_json(text)
    except json.JSONDecodeError as exc:
        field = f"line {exc.lineno} column {exc.colno}"
        raise ValidationFailure(
            "invalid_json", field, "preferences source is not valid JSON", source=source
        ) from exc
    except (_DuplicateJsonKey, ValueError, RecursionError) as exc:
        raise ValidationFailure(
            "invalid_json", None, "preferences source is not valid JSON", source=source
        ) from exc


def _display_path(file_path: Path) -> str:
    """生成仅含文件路径的显示字符串。"""
    return file_path.as_posix()


def _count_preferences(preferences: dict) -> dict:
    """统计已校验偏好对象各字符串数组字段的元素数量，不读取内容输出。"""
    counts: dict[str, int] = {}
    role_preferences = preferences.get("role_preferences")
    if isinstance(role_preferences, dict):
        for key in ALLOWED_ROLE_PREFERENCES:
            if key in role_preferences:
                counts[key] = len(role_preferences[key])
    for key in ("reply_guidance", "sensitive_topics"):
        if key in preferences:
            counts[key] = len(preferences[key])
    return counts


def _merge_preferences(profile_preferences: dict | None, file_preferences: dict | None) -> dict | None:
    """按字段级优先级合并 profile.preferences 与独立偏好文件（后者同名字段覆盖）。"""
    if profile_preferences is None and file_preferences is None:
        return None
    merged: dict = dict(profile_preferences or {})
    for key, value in (file_preferences or {}).items():
        if (
            key == "role_preferences"
            and isinstance(merged.get(key), dict)
            and isinstance(value, dict)
        ):
            merged[key] = {**merged[key], **value}
        else:
            merged[key] = value
    return merged


def _load_source(
    repo_root: Path, source: str, path: Path, explicit: bool
) -> tuple[dict | None, dict | None, str]:
    """读取并校验单个来源；返回（偏好对象、来源摘要、状态）。"""
    exists = path.exists()
    if not exists:
        if explicit:
            _load_json(path, source)  # 抛出稳定的 file_not_found / profile_not_found
        return None, None, "missing"

    if not path.is_file():
        raise ValidationFailure(
            "file_unreadable", None, "preferences source is not a regular file", source=source
        )

    data = _load_json(path, source)
    if not isinstance(data, dict):
        raise ValidationFailure(
            "not_an_object", None, f"{source} JSON must be an object", source=source
        )

    preferences: dict | None = None
    if source == "profile":
        if "preferences" not in data or data["preferences"] is None:
            status = "no_preferences"
        else:
            raw_preferences = data["preferences"]
            if not isinstance(raw_preferences, dict):
                raise ValidationFailure(
                    "invalid_type", "preferences", "expected an object", source=source
                )
            _validate_schema(raw_preferences, field_prefix="preferences.", source=source)
            preferences = raw_preferences
            status = "valid"
    else:
        _validate_schema(data, source=source)
        preferences = data
        status = "valid"

    _validate_git_state(repo_root, path, source)
    summary: dict = {"path": _display_path(path), "status": status}
    if preferences is not None:
        summary["counts"] = _count_preferences(preferences)
    else:
        summary["counts"] = {}
    return preferences, summary, status


def check_preferences(
    repo_root: Path,
    file_path: Path | None = None,
    profile_path: Path | None = None,
    *,
    explicit_file: bool = False,
    explicit_profile: bool = False,
) -> dict:
    """执行 profile 与独立偏好文件的校验并返回单行输出对象。"""
    paths: dict[str, Path] = {}
    if file_path is not None:
        paths["file"] = file_path
    if profile_path is not None:
        paths["profile"] = profile_path

    loaded: dict[str, dict | None] = {"profile": None, "file": None}
    sources: dict[str, dict] = {}
    try:
        if "profile" in paths:
            preferences, summary, _ = _load_source(
                repo_root, "profile", paths["profile"], explicit_profile
            )
            loaded["profile"] = preferences
            if summary is not None:
                sources["profile"] = summary
            else:
                sources["profile"] = {
                    "path": _display_path(paths["profile"]),
                    "status": "missing",
                    "counts": {},
                }
        if "file" in paths:
            preferences, summary, _ = _load_source(
                repo_root, "file", paths["file"], explicit_file
            )
            loaded["file"] = preferences
            if summary is not None:
                sources["file"] = summary
            else:
                sources["file"] = {
                    "path": _display_path(paths["file"]),
                    "status": "missing",
                    "counts": {},
                }
    except ValidationFailure as failure:
        source_path = paths.get(failure.source or "")
        payload = _failure_payload(
            _display_path(source_path) if source_path else _display_path(repo_root),
            failure,
        )
        payload["exit_code"] = failure.exit_code
        return payload

    merged = _merge_preferences(loaded["profile"], loaded["file"])
    payload: dict = {
        "ok": True,
        "sources": sources,
        "counts": _count_preferences(merged) if merged is not None else {},
    }
    if merged is not None:
        payload["schema_version"] = 1
    return payload


def _build_parser() -> argparse.ArgumentParser:
    """构造命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        description="Validate local personal preferences without printing their values."
    )
    parser.add_argument(
        "--file",
        default=None,
        help=f"Path to local preferences JSON file (default when no options: {DEFAULT_FILE_RELATIVE})",
    )
    parser.add_argument(
        "--profile",
        default=None,
        help=(
            "Path to local profile JSON carrying optional top-level preferences "
            f"(default when no options: {DEFAULT_PROFILE_RELATIVE})"
        ),
    )
    parser.add_argument(
        "--repo-root",
        default=".",
        help="Repository root used for git ignore/track checks (default: current directory)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """命令行入口：解析参数、校验来源并返回稳定退出码。"""
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else EXIT_ARGUMENT

    repo_root = Path(args.repo_root).resolve()
    explicit_file = args.file is not None
    explicit_profile = args.profile is not None

    def resolve(value: str | None, default_relative: str) -> Path:
        """把命令行路径解析为绝对路径，默认路径相对仓库根。"""
        if value is None:
            return repo_root / default_relative
        candidate = Path(value)
        return candidate if candidate.is_absolute() else (repo_root / candidate)

    if not explicit_file and not explicit_profile:
        file_path: Path | None = resolve(None, DEFAULT_FILE_RELATIVE)
        profile_path: Path | None = resolve(None, DEFAULT_PROFILE_RELATIVE)
    else:
        file_path = resolve(args.file, DEFAULT_FILE_RELATIVE) if explicit_file else None
        profile_path = resolve(args.profile, DEFAULT_PROFILE_RELATIVE) if explicit_profile else None

    try:
        payload = check_preferences(
            repo_root,
            file_path=file_path,
            profile_path=profile_path,
            explicit_file=explicit_file,
            explicit_profile=explicit_profile,
        )
    except Exception as exc:  # noqa: BLE001 - last-resort output must stay redacted
        payload = {
            "ok": False,
            "error": {
                "code": "internal_error",
                "message": "unexpected validation error",
                "exception_type": type(exc).__name__,
            },
        }
        payload["exit_code"] = EXIT_VALIDATION
    exit_code = int(payload.pop("exit_code", EXIT_OK if payload.get("ok") else EXIT_VALIDATION))
    _emit(payload)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
