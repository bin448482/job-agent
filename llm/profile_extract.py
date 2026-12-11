"""从已核验的人工答复中结构化抽取待确认画像候选，不直接写画像。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .client import request_json
from .preflight import validate_prompt_file
from .resume_data import ResumeData, ResumeEntry
from .schemas import StrictModel
from config.settings import Settings

_PROMPT_DIRECTORY = Path(__file__).resolve().parent / "prompts"
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?%?")
_MAX_ENTRIES = 3


class ProfileExtractInput(StrictModel):
    """承载一次抽取的问题上下文与候选人答复原文。"""

    question: str | None = None
    answer: str


@dataclass(frozen=True)
class ProfileExtractResult:
    """返回通过溯源过滤的候选条目或稳定错误码。"""

    entries: tuple[ResumeEntry, ...] = ()
    filtered_count: int = 0
    error_code: str | None = None


def _normalized(text: str) -> str:
    """归一空白与大小写，供数字溯源和文本去重比较。"""

    return " ".join(text.casefold().split())


def _numbers(text: str) -> set[str]:
    """提取文本中的数字记号（去除千分位逗号）。"""

    return {match.group(0).replace(",", "") for match in _NUMBER.finditer(text)}


def extract_profile_candidates(
    settings: Settings,
    question: str | None,
    answer: str,
    *,
    transport: Any = None,
    prompt_dir: str | Path | None = None,
    observer: Any = None,
) -> ProfileExtractResult:
    """调用受限模型抽取候选，并丢弃数字无原文依据或重复的条目。"""

    prompt_path = (
        Path(prompt_dir) / "profile_extract" / "system.md"
        if prompt_dir
        else _PROMPT_DIRECTORY / "profile_extract" / "system.md"
    )
    prompt = validate_prompt_file(prompt_path)
    if not prompt.valid:
        return ProfileExtractResult(error_code=prompt.error_code or "llm_prompt_invalid")
    cleaned_answer = (answer or "").strip()
    if not cleaned_answer:
        return ProfileExtractResult(error_code="input_invalid")
    cleaned_question = question.strip()[:2_000] if isinstance(question, str) and question.strip() else None
    try:
        payload = ProfileExtractInput(
            question=cleaned_question,
            answer=cleaned_answer[:4_000],
        )
    except Exception:
        return ProfileExtractResult(error_code="input_invalid")
    call = request_json(
        settings,
        prompt.text or "",
        payload,
        response_schema=ResumeData,
        transport=transport,
        include_task_in_input=True,
        observer=observer,
        stage="profile_extract",
    )
    if call.error_code:
        return ProfileExtractResult(error_code=call.error_code)
    try:
        data = ResumeData.model_validate(call.value)
    except Exception:
        return ProfileExtractResult(error_code="profile_extract_invalid")
    answer_numbers = _numbers(cleaned_answer[:4_000])
    seen: set[str] = set()
    entries: list[ResumeEntry] = []
    filtered = 0
    for entry in data.entries:
        key = _normalized(entry.text)
        if key in seen or not (_numbers(entry.topic) | _numbers(entry.text)) <= answer_numbers:
            filtered += 1
            continue
        seen.add(key)
        entries.append(entry)
    return ProfileExtractResult(
        entries=tuple(entries[:_MAX_ENTRIES]),
        filtered_count=filtered,
    )


__all__ = ["ProfileExtractInput", "ProfileExtractResult", "extract_profile_candidates"]
