"""按本机可选偏好与岗位材料做确定性岗位匹配分级（matched/uncertain/mismatch）。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from llm.schemas import HrPreferences, RolePreferences

GRADE_MATCHED = "matched"
GRADE_UNCERTAIN = "uncertain"
GRADE_MISMATCH = "mismatch"

# 通用招聘语气与纯请求卡识别；不包含任何具体行业、岗位或回复偏好。
_RECRUIT_SIGNAL = re.compile(
    r"(?:招聘|诚聘|诚招|急招|在招|招收|聘请|岗位职责|职位描述|工作内容|任职要求|岗位要求|"
    r"有(?:个|一份|一个)?岗位|岗位(?:在招|正在招聘|招)|新岗位|"
    r"(?:可以|想|方便)?聊聊[^。！？!?\n]{0,6}岗位|岗位[^。！？!?\n]{0,6}聊聊|"
    r"我们(?:这边|这里|公司)?(?:有|在招|需要)(?:个|一名|一位)?[^。！？!?\n]{0,8}(?:岗位|职位))",
    re.IGNORECASE,
)
_ROLE_CONTEXT_FREE_REQUEST = re.compile(
    r"(?:交换|互加|添加|加)(?:一下)?(?:微信|电话|手机号|联系方式)|"
    r"(?:微信|电话|手机号|联系方式).{0,8}(?:是否同意|交换|互换)|"
    r"(?:附件)?简历.{0,12}(?:是否同意|发来|发送|提供|上传|给我)|"
    r"(?:我想要|想要).{0,12}(?:简历|附件|微信|电话|联系方式)",
    re.IGNORECASE,
)
_SALARY_RANGE = re.compile(
    r"(?P<low>\d+(?:\.\d+)?)\s*(?:[kK千])?\s*[-~到至]\s*"
    r"(?P<high>\d+(?:\.\d+)?)\s*[kK千]"
)
_SALARY_FROM = re.compile(
    r"(?P<value>\d+(?:\.\d+)?)\s*[kK千]\s*(?:以上|起)"
)
_SALARY_SINGLE = re.compile(r"(?<!\d)(?P<value>\d+(?:\.\d+)?)\s*[kK千](?![A-Za-z])")
_EXPECTED_SALARY_FACT = re.compile(
    r"(?:期望|预期|目标|要求|理想)[^。；;\n]{0,16}?(?:薪资|月薪|年薪|工资|待遇|package)"
    r"[^。；;\n]{0,20}?(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>[kK千万])",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class RoleFitEvaluation:
    """保存确定性岗位匹配分级、稳定类别及关键信号，不含原始聊天或画像正文。"""

    grade: str
    category: str
    has_role_signal: bool = False
    has_tech_direction: bool = False
    has_language_fact: bool = False
    below_salary_floor: bool = False


def _normalize(text: object) -> str:
    """折叠大小写与空白，供本地偏好词项做保守子串匹配。"""

    return " ".join(str(text).casefold().split()) if text is not None else ""


def _matches(terms: Iterable[str], text: str) -> bool:
    """判断文本是否命中任一本地偏好词项；空词项列表永不命中。"""

    normalized = _normalize(text)
    if not normalized:
        return False
    return any(_normalize(term) in normalized for term in terms if _normalize(term))


def _salary_ceiling(text: str) -> float | None:
    """从岗位与招聘消息中解析唯一明确的薪资上限（单位千）；歧义返回 None。"""

    ranges: set[tuple[float, float]] = set()
    for match in _SALARY_RANGE.finditer(text):
        low = float(match.group("low"))
        high = float(match.group("high"))
        if high < low:
            low, high = high, low
        ranges.add((low, high))
    if len(ranges) == 1:
        return next(iter(ranges))[1]
    if len(ranges) > 1:
        return None
    if _SALARY_FROM.search(text):
        return None
    singles = {float(match.group("value")) for match in _SALARY_SINGLE.finditer(text)}
    if len(singles) == 1:
        return next(iter(singles))
    return None


def _expected_salary_floor(texts: Iterable[str]) -> int | None:
    """从画像事实中保守解析明确的期望薪资底线（单位千），仅作兜底。"""

    values: list[int] = []
    for text in texts:
        for match in _EXPECTED_SALARY_FACT.finditer(text):
            try:
                value = float(match.group("value"))
            except ValueError:
                continue
            if match.group("unit") == "万":
                value *= 10
            if value >= 1:
                values.append(int(value))
    return max(values) if values else None


def evaluate_role_fit(
    fact_texts: Iterable[str],
    *,
    job_title: str | None = "",
    job_company: str | None = "",
    job_description: str | None = "",
    job_salary: str | None = "",
    recruiter_title: str | None = "",
    message_texts: Iterable[str] = (),
    salary_floor_k: int | None = None,
    preferences: HrPreferences | None = None,
) -> RoleFitEvaluation:
    """结合本机可选岗位偏好与岗位标题/公司/职责/薪资/HR 消息做保守分级。

    没有本地偏好或偏好词项为空时采用中性默认：不按行业类别拒绝或放行，仅在
    本地薪资底线高于岗位薪资区间上限时按 below_salary_floor 归为 mismatch；
    配置了偏好词项后，明确命中排除词且未命中优先词为 mismatch（preference_avoid），
    同时命中优先词与排除词为 uncertain（mixed_role_signals），仅命中优先词为
    matched，配置偏好但未命中优先词或仅有岗位信号/缺岗位上下文为 uncertain。
    """

    texts = [str(value) for value in fact_texts if isinstance(value, str) and value.strip()]
    role: RolePreferences | None = (
        preferences.role_preferences if preferences is not None else None
    )
    priority_terms = list(role.priority) if role is not None else []
    avoid_terms = list(role.avoid) if role is not None else []

    parts = [
        value for value in (
            job_title, job_company, job_description, job_salary, recruiter_title,
            *message_texts,
        )
        if isinstance(value, str) and value.strip()
    ]
    scope = "\n".join(parts)
    ceiling = _salary_ceiling(scope)
    effective_floor = salary_floor_k
    if not isinstance(effective_floor, int) or isinstance(effective_floor, bool) or effective_floor <= 0:
        effective_floor = _expected_salary_floor(texts)
    below_salary_floor = (
        isinstance(effective_floor, int)
        and not isinstance(effective_floor, bool)
        and effective_floor > 0
        and ceiling is not None
        and ceiling < effective_floor
    )

    preference_active = bool(priority_terms or avoid_terms)
    priority_match = _matches(priority_terms, scope)
    avoid_match = _matches(avoid_terms, scope)
    context_role = bool(
        isinstance(job_title, str) and job_title.strip()
        or isinstance(job_description, str) and job_description.strip()
    )
    recruit_signal = bool(_RECRUIT_SIGNAL.search(scope))
    role_signal = bool(context_role or recruit_signal or priority_match or avoid_match)

    if below_salary_floor and not priority_match:
        if avoid_match:
            grade, category = GRADE_MISMATCH, "preference_avoid"
        else:
            grade, category = GRADE_MISMATCH, "below_salary_floor"
    elif avoid_match and not priority_match:
        grade, category = GRADE_MISMATCH, "preference_avoid"
    elif avoid_match and priority_match:
        grade, category = GRADE_UNCERTAIN, "mixed_role_signals"
    elif priority_match:
        grade, category = GRADE_MATCHED, "matched_preference"
    elif not preference_active:
        grade, category = GRADE_MATCHED, "neutral_default"
    elif _ROLE_CONTEXT_FREE_REQUEST.search(scope) and not context_role:
        # 纯联系方式/附件请求卡本身不提供岗位方向证据，不能据此默认 matched。
        grade, category = GRADE_UNCERTAIN, "role_context_missing"
    elif role_signal:
        grade, category = GRADE_UNCERTAIN, "no_preference_match"
    else:
        grade, category = GRADE_MATCHED, "no_role_signal"

    return RoleFitEvaluation(
        grade=grade,
        category=category,
        has_role_signal=role_signal,
        has_tech_direction=False,
        has_language_fact=False,
        below_salary_floor=below_salary_floor,
    )


__all__ = [
    "GRADE_MATCHED", "GRADE_UNCERTAIN", "GRADE_MISMATCH",
    "RoleFitEvaluation", "evaluate_role_fit",
]
