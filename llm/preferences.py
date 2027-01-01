"""加载并合并本机可选 HR 偏好（profile.preferences 与 data/preferences.json）为模型请求偏好上下文。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError

from .client import DuplicateJsonKey, parse_json
from .schemas import DecisionPreferences, HrPreferences, RolePreferences

PREFERENCES_RELATIVE_PATH = Path("data") / "preferences.json"


@dataclass(frozen=True)
class PreferencesLoadResult:
    """区分缺失（中性默认）、有效本机偏好和稳定解析错误。"""

    preferences: HrPreferences | None = field(default=None, repr=False)
    error_code: str | None = None
    present: bool = False

    @property
    def valid(self) -> bool:
        """指示文件缺失或已通过严格合同校验。"""

        return self.error_code is None


def neutral_preferences() -> HrPreferences:
    """返回不含任何岗位方向、主题或回复偏好的中性安全默认。"""

    return HrPreferences(schema_version=1)


def default_preferences_path(root: str | Path | None = None) -> Path:
    """返回本机默认偏好文件路径 data/preferences.json；该路径受 data/ 忽略。"""

    base = Path(root) if root is not None else Path.cwd()
    return base / PREFERENCES_RELATIVE_PATH


def load_hr_preferences(path: str | Path | None = None) -> PreferencesLoadResult:
    """读取可选本机偏好；文件不存在返回中性默认，非法内容返回稳定错误码。"""

    target = Path(path) if path is not None else default_preferences_path()
    if not target.exists():
        return PreferencesLoadResult(preferences=neutral_preferences(), present=False)
    try:
        value = parse_json(target.read_text(encoding="utf-8"))
    except (DuplicateJsonKey, OSError, UnicodeDecodeError, ValueError, RecursionError):
        return PreferencesLoadResult(error_code="preferences_invalid", present=True)
    try:
        preferences = HrPreferences.model_validate(value)
    except ValidationError:
        return PreferencesLoadResult(error_code="preferences_invalid", present=True)
    return PreferencesLoadResult(preferences=preferences, present=True)


def merge_preferences(
    base: HrPreferences | None,
    override: HrPreferences | None,
) -> HrPreferences | None:
    """字段级合并偏好：override 显式提供的字段覆盖 base，未提供字段继承 base。"""

    if base is None:
        return override
    if override is None:
        return base
    updates: dict[str, object] = {}
    for name in HrPreferences.model_fields:
        if name == "schema_version" or name not in override.model_fields_set:
            continue
        value = getattr(override, name)
        if name == "role_preferences" and isinstance(value, RolePreferences):
            base_role = base.role_preferences
            if isinstance(base_role, RolePreferences):
                role_updates = {
                    role_name: getattr(value, role_name)
                    for role_name in RolePreferences.model_fields
                    if role_name in value.model_fields_set
                }
                value = RolePreferences.model_validate({
                    **base_role.model_dump(), **role_updates,
                })
        updates[name] = value
    return base.model_copy(update=updates)


def attach_preferences_for_profile(profile, root: str | Path | None = None):
    """合并 profile.preferences 与 data/preferences.json 后附加到画像对象。"""

    if profile is None or not hasattr(profile, "model_copy"):
        return profile
    result = load_hr_preferences(default_preferences_path(root))
    if not result.valid:
        raise ValueError(result.error_code or "preferences_invalid")
    base = getattr(profile, "preferences", None)
    override = result.preferences if result.present else None
    merged = merge_preferences(base, override)
    if merged is not base:
        return profile.model_copy(update={"preferences": merged})
    return profile


def decision_preferences(preferences: HrPreferences | None) -> DecisionPreferences | None:
    """把本机偏好压缩为注入决策请求的上下文；无有效偏好时返回 None。"""

    if preferences is None:
        return None
    role = preferences.role_preferences
    priority = list(role.priority) if role is not None else []
    avoid = list(role.avoid) if role is not None else []
    notes = list(role.notes) if role is not None else []
    guidance = list(preferences.reply_guidance)
    topics = list(preferences.sensitive_topics)
    disclosure_note = preferences.disclosure_note
    if not (
        priority or avoid or notes or guidance or topics
        or (isinstance(disclosure_note, str) and disclosure_note.strip())
    ):
        return None
    return DecisionPreferences(
        role_priority=priority,
        role_avoid=avoid,
        role_notes=notes,
        reply_guidance=guidance,
        sensitive_topics=topics,
        disclosure_note=disclosure_note,
    )


__all__ = [
    "PREFERENCES_RELATIVE_PATH", "PreferencesLoadResult",
    "attach_preferences_for_profile", "decision_preferences",
    "default_preferences_path", "load_hr_preferences", "merge_preferences",
    "neutral_preferences",
]
