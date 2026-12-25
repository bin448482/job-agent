"""共享画像、提示词、依赖和隐私状态的只读预检函数。"""

from __future__ import annotations

import hashlib
import importlib.metadata
import math
import re
import subprocess
from dataclasses import dataclass, field, replace
from pathlib import Path

from pydantic import BaseModel, ValidationError

from config.env import ConfigError, read_env_file
from config.settings import Settings
from .client import DuplicateJsonKey, Transport, parse_json, request_json
from .client import validate_llm_settings
from .schemas import Profile, ProjectedFact

_PROMPT_VERSION = re.compile(r"^<!--\s*version:\s*([a-zA-Z0-9_.-]+)\s*-->$")
_POINTER_MARKERS = (
    "以简历为准", "以附件为准", "见简历", "详见简历", "参考简历", "见附件",
    "详见附件", "见下方", "见上方", "见下文", "见上文", "如下", "my_resume",
)
MAX_PROJECTED_FACTS = 40
MAX_PROJECTED_CHARS = 3_000
MAX_PROJECTED_FACT_CHARS = 2_000
_PROMPTS_DIRECTORY = Path(__file__).resolve().parent / "prompts"


class _ConnectivityProbe(BaseModel):
    """仅携带固定合成标记，不读取画像或会话数据。"""

    probe: str = "job-agent synthetic probe"


def probe_llm_connectivity(
    settings: Settings, *, transport: Transport | None = None, timeout_s: float = 15.0,
) -> str | None:
    """以独立短超时发送一次固定合成请求，返回稳定错误码或连通成功的 None。"""

    config_error = validate_llm_settings(settings)
    if config_error:
        return config_error
    for value in (timeout_s, settings.llm_timeout_s):
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or value <= 0):
            return "llm_config_invalid"
    result = request_json(
        replace(settings, llm_timeout_s=min(timeout_s, settings.llm_timeout_s)),
        'Return exactly the JSON object {"probe":"job-agent synthetic probe"}.',
        _ConnectivityProbe(),
        transport=transport,
    )
    if result.error_code:
        return result.error_code
    if result.value != {"probe": "job-agent synthetic probe"}:
        return "llm_probe_invalid"
    return None


@dataclass(frozen=True)
class PromptValidation:
    """返回提示词版本与散列；正文仅供协议调用，不参与 repr。"""

    version: str | None = None
    sha256: str | None = None
    error_code: str | None = None
    text: str | None = field(default=None, repr=False)

    @property
    def valid(self) -> bool:
        """指示提示词是否包含可读版本和非空 UTF-8 正文。"""

        return self.error_code is None and self.version is not None and self.text is not None


@dataclass(frozen=True)
class ProfileLoadResult:
    """区分有效本机画像和稳定错误码，不携带解析异常或原文。"""

    profile: Profile | None = field(default=None, repr=False)
    error_code: str | None = None

    @property
    def valid(self) -> bool:
        """指示画像是否通过严格合同校验。"""

        return self.profile is not None and self.error_code is None


@dataclass(frozen=True)
class ProfileProjection:
    """提供仅含可答事实的有界投影及非敏感遗漏键。"""

    facts: tuple[ProjectedFact, ...] = field(repr=False)
    omitted_fact_keys: tuple[str, ...]


@dataclass(frozen=True)
class LlmPreflightResult:
    """汇总工作流启动前的配置、合同、prompt 和画像隐私状态。"""

    blocking_codes: tuple[str, ...]
    profile_revision: int | None = None
    answerable_fact_count: int = 0
    omitted_fact_count: int = 0
    profile_tracked: bool | None = None
    profile_ignored: bool | None = None
    prompt_versions: tuple[tuple[str, str], ...] = ()
    prompt_hashes: tuple[tuple[str, str], ...] = ()

    @property
    def ok(self) -> bool:
        """指示阻断项是否为空。"""

        return not self.blocking_codes


def prompt_path(name: str, prompt_dir: str | Path | None = None) -> Path:
    """按调用方覆盖目录或内置提示词目录定位系统提示词。"""

    root = Path(prompt_dir) if prompt_dir is not None else _PROMPTS_DIRECTORY
    return root / name / "system.md"


def validate_prompt_file(path: str | Path) -> PromptValidation:
    """验证 UTF-8 提示词首行版本标记并返回版本、SHA-256 与正文。"""

    try:
        content = Path(path).read_bytes().decode("utf-8")
    except FileNotFoundError:
        return PromptValidation(error_code="llm_prompt_missing")
    except (OSError, UnicodeDecodeError):
        return PromptValidation(error_code="llm_prompt_invalid")
    lines = content.splitlines()
    match = _PROMPT_VERSION.fullmatch(lines[0].strip()) if lines else None
    body = "\n".join(lines[1:]).strip()
    if not match or not body:
        return PromptValidation(error_code="llm_prompt_invalid")
    return PromptValidation(
        version=match.group(1),
        sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
        text=body,
    )


def load_profile(path: str | Path) -> ProfileLoadResult:
    """从指定本机文件严格读取画像，解析失败时仅返回稳定错误码。"""

    try:
        value = parse_json(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ProfileLoadResult(error_code="profile_missing")
    except DuplicateJsonKey:
        return ProfileLoadResult(error_code="profile_duplicate_key")
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        return ProfileLoadResult(error_code="profile_invalid")
    try:
        profile = Profile.model_validate(value)
    except ValidationError:
        return ProfileLoadResult(error_code="profile_invalid")
    return ProfileLoadResult(profile=profile)


def _is_pointer_fact(text: str) -> bool:
    """识别仅指向简历、附件或其他段落、没有可直接回答值的事实。"""

    normalized = " ".join(text.casefold().split())
    return any(marker.casefold() in normalized for marker in _POINTER_MARKERS)


def project_profile(profile: Profile) -> ProfileProjection:
    """按权限、指针规则、去重和上限生成模型可见事实。"""

    projected: list[ProjectedFact] = []
    omitted: list[str] = []
    seen_text: set[str] = set()
    total_chars = 0
    for fact in profile.facts:
        if fact.handling != "answerable" or _is_pointer_fact(fact.text):
            continue
        normalized_text = " ".join(fact.text.casefold().split())
        if normalized_text in seen_text:
            omitted.append(fact.id)
            continue
        if (len(fact.text) > MAX_PROJECTED_FACT_CHARS
                or len(projected) >= MAX_PROJECTED_FACTS
                or total_chars + len(fact.text) > MAX_PROJECTED_CHARS):
            omitted.append(fact.id)
            continue
        seen_text.add(normalized_text)
        total_chars += len(fact.text)
        projected.append(ProjectedFact(
            id=fact.id,
            topic=fact.topic,
            text=fact.text,
            kind=fact.kind,
            source_revision=fact.source_revision,
        ))
    return ProfileProjection(facts=tuple(projected), omitted_fact_keys=tuple(omitted))


def _profile_privacy_state(path: Path, repo_root: Path) -> tuple[bool | None, bool | None]:
    """用 Git 的只读查询确认画像没有被跟踪且受忽略规则保护。"""

    try:
        resolved_root = repo_root.resolve()
        resolved_path = path.resolve()
        relative = resolved_path.relative_to(resolved_root).as_posix()
        tracked_result = subprocess.run(
            ["git", "-C", str(resolved_root), "ls-files", "--error-unmatch", "--", relative],
            capture_output=True,
            check=False,
            text=True,
        )
        ignored_result = subprocess.run(
            ["git", "-C", str(resolved_root), "check-ignore", "--quiet", "--", relative],
            capture_output=True,
            check=False,
        )
    except (OSError, ValueError):
        return None, None
    if tracked_result.returncode not in {0, 1} or ignored_result.returncode not in {0, 1}:
        return None, None
    return tracked_result.returncode == 0, ignored_result.returncode == 0


def check_llm_preflight(
    settings: Settings,
    profile_path: str | Path,
    *,
    repo_root: str | Path | None = None,
    prompt_dir: str | Path | None = None,
    env_path: str | Path | None = None,
    probe: bool = False,
) -> LlmPreflightResult:
    """共用配置、画像和隐私预检；无阻断时可追加一次固定合成连通探针。"""

    blocking: list[str] = []
    config_error = validate_llm_settings(settings)
    if config_error:
        blocking.append(config_error)
    try:
        pydantic_version = importlib.metadata.version("pydantic")
        if int(pydantic_version.split(".", 1)[0]) < 2:
            blocking.append("pydantic_version_unsupported")
    except (importlib.metadata.PackageNotFoundError, ValueError):
        blocking.append("pydantic_unavailable")

    profile_result = load_profile(profile_path)
    profile = profile_result.profile
    if profile is None:
        blocking.append(profile_result.error_code or "profile_invalid")
        projection = ProfileProjection((), ())
    else:
        projection = project_profile(profile)

    profile_file = Path(profile_path)
    root = Path(repo_root) if repo_root is not None else Path(__file__).resolve().parents[1]
    env_file = Path(env_path) if env_path is not None else root / ".env"
    if not env_file.is_file():
        blocking.append("llm_env_missing")
    else:
        try:
            read_env_file(env_file)
        except (ConfigError, OSError, UnicodeDecodeError):
            blocking.append("llm_env_invalid")
    tracked, ignored = _profile_privacy_state(profile_file, root)
    if tracked is not False or ignored is not True:
        blocking.append("profile_privacy_invalid")

    directory = Path(prompt_dir) if prompt_dir is not None else Path(__file__).parent / "prompts"
    prompt_versions: list[tuple[str, str]] = []
    prompt_hashes: list[tuple[str, str]] = []
    for name, relative in (
        ("hr_decision", Path("hr_decision/system.md")),
        ("holding_message", Path("holding_message/system.md")),
        ("ui_recovery", Path("ui_recovery/system.md")),
    ):
        validation = validate_prompt_file(directory / relative)
        if not validation.valid:
            blocking.append(validation.error_code or "llm_prompt_invalid")
            continue
        prompt_versions.append((name, validation.version or ""))
        prompt_hashes.append((name, validation.sha256 or ""))

    if probe and not blocking:
        probe_error = probe_llm_connectivity(settings)
        if probe_error:
            blocking.append(probe_error)

    return LlmPreflightResult(
        blocking_codes=tuple(dict.fromkeys(blocking)),
        profile_revision=profile.source.revision if profile else None,
        answerable_fact_count=len(projection.facts),
        omitted_fact_count=len(projection.omitted_fact_keys),
        profile_tracked=tracked,
        profile_ignored=ignored,
        prompt_versions=tuple(prompt_versions),
        prompt_hashes=tuple(prompt_hashes),
    )


__all__ = [
    "LlmPreflightResult", "ProfileLoadResult", "ProfileProjection",
    "PromptValidation", "check_llm_preflight", "load_profile", "project_profile",
    "prompt_path", "probe_llm_connectivity", "validate_prompt_file",
]
