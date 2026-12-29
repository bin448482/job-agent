"""检查公开仓库 tracked/staged 文件是否包含敏感路径或本机真实偏好值。"""

from __future__ import annotations

import argparse
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PREFERENCES_PATH = "data/preferences.json"
DEFAULT_PROFILE_PATH = "llm/profile/profile.local.json"
MAX_SCAN_BYTES = 1_000_000
ALLOWED_ENV_FILES = frozenset({".env.example", ".env.sample", ".env.template"})
PRIVATE_KEY_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".ppk")
PRIVATE_KEY_PREFIXES = ("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa")
PREFERENCE_FIELDS = ("reply_guidance", "sensitive_topics", "disclosure_note")
ROLE_PREFERENCE_FIELDS = ("priority", "avoid", "notes")


@dataclass(frozen=True)
class Violation:
    """保存一条仅含相对路径、规则名与字段路径的隐私违规记录。"""

    path: str
    rule: str
    field: str = ""

    def to_dict(self) -> dict[str, str]:
        """转换为稳定字段顺序的 JSON 友好字典，不包含任何原值。"""
        payload = {"path": self.path, "rule": self.rule}
        if self.field:
            payload["field"] = self.field
        return payload


@dataclass(frozen=True)
class PrivacyReport:
    """保存一次隐私检查的文件数量、违规列表与通过结论。"""

    checked_paths: int
    violations: tuple[Violation, ...]

    @property
    def ok(self) -> bool:
        """当且仅当没有任何违规时视为通过。"""
        return not self.violations

    def to_dict(self) -> dict[str, Any]:
        """转换为单行 JSON 输出用的稳定结构。"""
        return {
            "ok": self.ok,
            "checked_paths": self.checked_paths,
            "violations": [item.to_dict() for item in self.violations],
        }


class _GitError(RuntimeError):
    """表示当前目录不是可用 Git 仓库或 Git 命令执行失败。"""


def _run_git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    """在指定仓库根执行只读 Git 命令并返回原始字节结果。"""
    try:
        return subprocess.run(
            ["git", "-C", str(repo_root), *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    except OSError as exc:
        raise _GitError("git executable unavailable") from exc


def _list_index_paths(repo_root: Path) -> list[str]:
    """列出 Git index 中所有 tracked 与 staged 文件的仓库相对路径。"""
    completed = _run_git(repo_root, "ls-files", "-z", "--cached")
    if completed.returncode != 0:
        raise _GitError("repository unavailable")
    raw_paths = completed.stdout.split(b"\0")
    paths = [
        item.decode("utf-8", errors="surrogateescape")
        for item in raw_paths
        if item
    ]
    return sorted({path.replace("\\", "/") for path in paths})


def _is_ignored(repo_root: Path, relative_path: str) -> bool:
    """判断仓库相对路径是否命中 gitignore 规则（不要求文件真实存在）。"""
    completed = _run_git(
        repo_root, "check-ignore", "-q", "--no-index", "--", relative_path
    )
    return completed.returncode == 0


def _relative_to_root(repo_root: Path, path: Path) -> str | None:
    """把仓库内路径转为 POSIX 相对路径；仓库外路径返回 None。"""
    try:
        return path.resolve().relative_to(repo_root).as_posix()
    except ValueError:
        return None


def _match_sensitive_path(relative_path: str) -> str | None:
    """按公开仓库路径规则返回命中的规则名，合法公开文件返回 None。"""
    path = relative_path.replace("\\", "/")
    lower = path.lower()
    name = lower.rsplit("/", 1)[-1]
    if name.startswith(".env") and name not in ALLOWED_ENV_FILES:
        return "sensitive_env_file"
    if lower == "data" or lower.startswith("data/"):
        return "sensitive_data_path"
    if name.endswith(".local.json"):
        return "local_json_file"
    if lower.startswith("llm/profile/private/"):
        return "private_profile_path"
    if ".sqlite" in name:
        return "sqlite_file"
    if name.endswith(".log"):
        return "log_file"
    if name.endswith(PRIVATE_KEY_SUFFIXES) or name.startswith(PRIVATE_KEY_PREFIXES):
        return "private_key_file"
    if lower.startswith(".ssh/"):
        return "private_key_file"
    if "screenshot" in path.lower() or lower.startswith("screenshots/"):
        return "screenshot_file"
    return None


def _resolve_local_path(repo_root: Path, value: str | Path) -> Path:
    """把命令行传入的本地文件路径按仓库根优先解析为绝对路径。"""
    path = Path(value)
    if not path.is_absolute():
        path = repo_root / path
    return path


def _iter_string_values(value: Any, field_path: str) -> Iterator[tuple[str, str]]:
    """递归产出字段中的字符串值及其结构化字段路径，不输出值本身。"""
    if isinstance(value, str):
        yield field_path, value
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _iter_string_values(item, f"{field_path}[{index}]")
    elif isinstance(value, dict):
        for key in sorted(value):
            yield from _iter_string_values(value[key], f"{field_path}.{key}")


def _extract_preference_values(
    data: Any, *, prefix: str = ""
) -> list[tuple[str, str]]:
    """只提取偏好 schema 已知字段中的字符串值，用于公开仓库泄漏扫描。"""
    if not isinstance(data, dict):
        return []
    values: list[tuple[str, str]] = []
    role_preferences = data.get("role_preferences")
    if isinstance(role_preferences, dict):
        for key in ROLE_PREFERENCE_FIELDS:
            if key in role_preferences:
                values.extend(
                    _iter_string_values(
                        role_preferences[key],
                        f"{prefix}role_preferences.{key}",
                    )
                )
    for key in PREFERENCE_FIELDS:
        if key in data:
            values.extend(_iter_string_values(data[key], f"{prefix}{key}"))
    return values


def _load_preference_needles(
    path: Path, *, source: str
) -> tuple[list[tuple[str, str]], Violation | None]:
    """从本地偏好文件或 profile 的 preferences 字段读取待扫描真实值。"""
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return [], Violation(path=path.name, rule=f"{source}_file_unreadable")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return [], Violation(path=path.name, rule=f"{source}_file_invalid_json")
    if source == "profile":
        if not isinstance(data, dict):
            return [], Violation(path=path.name, rule="profile_file_invalid_json")
        preferences = data.get("preferences")
        if not isinstance(preferences, dict):
            return [], None
        extracted = _extract_preference_values(preferences, prefix="preferences.")
    else:
        extracted = _extract_preference_values(data)
    needles: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for field_path, raw_value in extracted:
        needle = raw_value.strip()
        if len(needle) < 2:
            continue
        key = (field_path, needle)
        if key in seen:
            continue
        seen.add(key)
        needles.append((field_path, needle))
    return needles, None


def _read_index_text(repo_root: Path, relative_path: str) -> str | None:
    """读取 Git index 中的公开文本文件并解码，二进制或过大文件返回 None。"""
    completed = _run_git(repo_root, "show", f":{relative_path}")
    if completed.returncode != 0:
        return None
    raw = completed.stdout
    if len(raw) > MAX_SCAN_BYTES:
        return None
    if b"\x00" in raw:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _check_local_path_guard(
    repo_root: Path,
    tracked: set[str],
    *,
    explicit_path: Path | None,
    default_relative: str,
    role: str,
) -> list[Violation]:
    """检查本地偏好与 profile 路径未被跟踪且被 gitignore 忽略。"""
    violations: list[Violation] = []
    if explicit_path is not None:
        relative = _relative_to_root(repo_root, explicit_path)
        if relative is None:
            return violations
    else:
        relative = default_relative
    if relative in tracked:
        violations.append(Violation(path=relative, rule=f"{role}_file_tracked"))
    if not _is_ignored(repo_root, relative):
        violations.append(Violation(path=relative, rule=f"{role}_file_not_ignored"))
    return violations


def check_repository(
    repo_root: Path | str,
    *,
    preferences_file: Path | str | None = None,
    profile_file: Path | str | None = None,
) -> PrivacyReport:
    """检查仓库公开索引路径与可选本机偏好值，返回不含原值的违规报告。"""
    root = Path(repo_root).resolve()
    try:
        indexed = _list_index_paths(root)
    except _GitError as exc:
        return PrivacyReport(
            checked_paths=0,
            violations=(Violation(path="", rule=str(exc).replace(" ", "_")),),
        )
    tracked = set(indexed)
    violations: list[Violation] = []
    for relative_path in indexed:
        rule = _match_sensitive_path(relative_path)
        if rule is not None:
            violations.append(Violation(path=relative_path, rule=rule))

    resolved_preferences = (
        _resolve_local_path(root, preferences_file)
        if preferences_file is not None
        else None
    )
    resolved_profile = (
        _resolve_local_path(root, profile_file) if profile_file is not None else None
    )
    violations.extend(
        _check_local_path_guard(
            root,
            tracked,
            explicit_path=resolved_preferences,
            default_relative=DEFAULT_PREFERENCES_PATH,
            role="preferences",
        )
    )
    violations.extend(
        _check_local_path_guard(
            root,
            tracked,
            explicit_path=resolved_profile,
            default_relative=DEFAULT_PROFILE_PATH,
            role="profile",
        )
    )

    needles: list[tuple[str, str]] = []
    sources: Iterable[tuple[str, Path | None]] = (
        ("preferences", resolved_preferences),
        ("profile", resolved_profile),
    )
    for source, path in sources:
        if path is None or not path.is_file():
            continue
        extracted, error = _load_preference_needles(path, source=source)
        if error is not None:
            violations.append(error)
        needles.extend(extracted)

    if needles:
        for relative_path in indexed:
            text = _read_index_text(root, relative_path)
            if text is None:
                continue
            for field_path, needle in needles:
                if needle in text:
                    violations.append(
                        Violation(
                            path=relative_path,
                            rule="preferences_value_leak",
                            field=field_path,
                        )
                    )

    unique = sorted(
        set(violations), key=lambda item: (item.path, item.rule, item.field)
    )
    return PrivacyReport(checked_paths=len(indexed), violations=tuple(unique))


def format_report(report: PrivacyReport) -> str:
    """把隐私检查报告格式化为不含任何真实偏好值的单行 JSON。"""
    return json.dumps(
        report.to_dict(), ensure_ascii=False, separators=(",", ":"), sort_keys=True
    )


def main(argv: Sequence[str] | None = None) -> int:
    """解析参数、运行隐私检查并输出单行 JSON，违规时返回非零退出码。"""
    parser = argparse.ArgumentParser(
        description="Check public repository paths and optional local preference leaks."
    )
    parser.add_argument(
        "--preferences-file",
        default=None,
        help="optional local preferences JSON whose string values must not leak",
    )
    parser.add_argument(
        "--profile",
        default=None,
        help="optional local profile JSON; only its preferences field is scanned",
    )
    parser.add_argument(
        "--repo-root",
        default=str(REPO_ROOT),
        help="repository root to inspect (defaults to this repository)",
    )
    args = parser.parse_args(argv)
    report = check_repository(
        Path(args.repo_root),
        preferences_file=args.preferences_file,
        profile_file=args.profile,
    )
    print(format_report(report))
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
