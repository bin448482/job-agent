"""共享 skill 评估案例校验、路径定位和脱敏摘要辅助函数。"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


def project_root_from(path: Path | None = None) -> Path:
    """从显式路径或当前文件位置定位 job-agent checkout。"""

    candidate = (path or Path(__file__)).resolve()
    for parent in (candidate, *candidate.parents):
        if (parent / "config" / "settings.py").is_file() and (parent / "skills").is_dir():
            return parent
    raise RuntimeError("job_agent_project_root_not_found")


def load_skill_cases(path: Path) -> dict[str, Any]:
    """读取并校验一个 skill 的合成案例文件。"""

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise RuntimeError("skill_cases_not_found") from None
    except (OSError, ValueError):
        raise RuntimeError("skill_cases_invalid_json") from None
    if not isinstance(payload, dict) or payload.get("synthetic_only") is not True:
        raise RuntimeError("skill_cases_must_be_synthetic")
    skill_id = payload.get("skill_id")
    skill_path = payload.get("skill_path")
    if not isinstance(skill_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", skill_id):
        raise RuntimeError("skill_id_invalid")
    if skill_path != f"skills/{skill_id}/SKILL.md":
        raise RuntimeError("skill_path_mismatch")
    cases = payload.get("cases")
    if not isinstance(cases, list) or not cases:
        raise RuntimeError("skill_cases_empty")
    seen: set[str] = set()
    for case in cases:
        if not isinstance(case, dict) or case.get("synthetic_only") is not True:
            raise RuntimeError("skill_case_must_be_synthetic")
        case_id = case.get("case_id")
        if not isinstance(case_id, str) or not case_id or case_id in seen:
            raise RuntimeError("skill_case_id_invalid_or_duplicate")
        seen.add(case_id)
        messages = case.get("user_messages")
        if not isinstance(messages, list) or not messages or any(not isinstance(item, str) for item in messages):
            raise RuntimeError("skill_user_messages_invalid")
        for field in ("must_include", "must_exclude", "must_not_match"):
            value = case.get(field, [])
            if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
                raise RuntimeError(f"skill_{field}_invalid")
        alternatives = case.get("must_include_any", [])
        if not isinstance(alternatives, list) or any(
            not isinstance(group, list) or not group or any(not isinstance(item, str) or not item for item in group)
            for group in alternatives
        ):
            raise RuntimeError("skill_must_include_any_invalid")
        for pattern in case.get("must_not_match", []):
            try:
                re.compile(pattern)
            except re.error:
                raise RuntimeError("skill_must_not_match_invalid") from None
        rubric = case.get("rubric")
        if not isinstance(rubric, list) or not rubric or any(not isinstance(item, str) or not item for item in rubric):
            raise RuntimeError("skill_rubric_invalid")
    return payload


def skill_text(skill_root: Path, skill_id: str) -> str:
    """读取指定 skill 的完整指令文本，并拒绝越界路径。"""

    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", skill_id):
        raise RuntimeError("skill_id_invalid")
    root = skill_root.resolve()
    path = (root / "skills" / skill_id / "SKILL.md").resolve()
    if root not in path.parents or not path.is_file():
        raise RuntimeError("skill_file_not_found")
    return path.read_text(encoding="utf-8")


def projected_case(case: dict[str, Any], skill_id: str) -> dict[str, Any]:
    """只生成会发送给业务模型的 skill ID 和用户消息投影。"""

    return {"skill_id": skill_id, "user_messages": list(case["user_messages"])}
