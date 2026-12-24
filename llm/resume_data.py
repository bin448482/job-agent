"""定义可校验的简历交换数据，并在确认后同步画像事实。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter, ValidationError, model_validator

from .preflight import _is_pointer_fact
from .resume_html import _SECTIONS
from .schemas import (
    FactId, FactKind, Profile, ProfileFact, ResumeSection, StrictModel,
)


class ResumeEntry(StrictModel):
    """保存一条不含身份或联系方式字段的简历事实。"""

    id: FactId
    section: ResumeSection
    topic: Annotated[str, Field(min_length=1, max_length=120)]
    text: Annotated[str, Field(min_length=1, max_length=2_000)]
    kind: FactKind = "fact"
    order: Annotated[int, Field(ge=0)] | None = None

    @model_validator(mode="after")
    def nonblank_content(self) -> "ResumeEntry":
        """拒绝仅由空白字符构成的主题或事实文本。"""

        if not self.topic.strip() or not self.text.strip():
            raise ValueError("resume_entry_empty")
        _validate_contact_fact(self.id, self.topic, self.text)
        return self


class ResumeData(StrictModel):
    """承载可回读的简历条目快照及其画像版本。"""

    schema_version: Literal[1]
    revision: Annotated[int, Field(ge=0)]
    entries: Annotated[list[ResumeEntry], Field(max_length=500)]

    @model_validator(mode="before")
    @classmethod
    def entry_count_is_bounded(cls, value: object) -> object:
        """用稳定错误码拒绝超过 Profile 上限的交换条目。"""

        if isinstance(value, dict) and isinstance(value.get("entries"), list):
            if len(value["entries"]) > 500:
                raise ValueError("resume_data_too_many_entries")
        return value

    @model_validator(mode="after")
    def unique_entry_ids(self) -> "ResumeData":
        """拒绝重复条目键，确保更新和差异始终有唯一目标。"""

        ids = [entry.id for entry in self.entries]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate_resume_entry_id")
        return self


@dataclass(frozen=True)
class ResumeDataDiff:
    """以输入顺序列出两份 ResumeData 的增删改与未变条目。"""

    added_ids: tuple[str, ...]
    updated_ids: tuple[str, ...]
    removed_ids: tuple[str, ...]
    unchanged_ids: tuple[str, ...]


class SupplementQuestion(StrictModel):
    """为一个缺失事实提供可直接询问用户的问题和回答格式。"""

    fact_id: FactId
    question: Annotated[str, Field(min_length=1, max_length=500)]
    section: ResumeSection
    example_format: Annotated[str, Field(min_length=1, max_length=200)]


def _validate_contact_fact(fact_id: str, topic: str, text: str) -> None:
    """复用 Profile 的既有校验口径拒绝联系方式键和联系方式文本。"""

    try:
        Profile.model_validate({
            "schema_version": 1,
            "source": {"kind": "fact_list_markdown", "revision": 0},
            "identity": {
                "disclosure": "虚构示例代聊", "first_reply_order": "answer_then_disclose",
            },
            "keeps_contact": False,
            "facts": [{
                "id": fact_id, "topic": topic, "text": text,
                "handling": "needs_human", "source_revision": 0,
            }],
        })
    except ValidationError as exc:
        if "profile_contact_data_forbidden" in str(exc):
            raise ValueError("profile_contact_data_forbidden") from None
        raise


def resume_data_from_profile(profile: Profile) -> ResumeData:
    """投影可答且非指针事实，按简历板块及稳定顺序生成交换快照。"""

    section_order = {key: index for index, (key, _) in enumerate(_SECTIONS)}
    selected = [
        (index, fact) for index, fact in enumerate(profile.facts)
        if fact.handling == "answerable" and not _is_pointer_fact(fact.text)
    ]
    selected.sort(key=lambda row: (
        section_order.get(row[1].section or "other", len(section_order)),
        row[1].order is None,
        row[1].order if row[1].order is not None else 0,
        row[0],
    ))
    return ResumeData(
        schema_version=1,
        revision=profile.source.revision,
        entries=[ResumeEntry(
            id=fact.id,
            section=fact.section or "other",
            topic=fact.topic,
            text=fact.text,
            kind=fact.kind,
            order=fact.order,
        ) for _, fact in selected],
    )


def facts_from_resume_data(
    data: ResumeData,
    *,
    confirmed_ids: set[str] | frozenset[str],
    source_revision: int,
    verified_at: str | None = None,
) -> list[ProfileFact]:
    """将交换条目转换为事实；未确认条目统一标为 needs_human。"""

    if any(entry.id in confirmed_ids for entry in data.entries) and (
        not isinstance(verified_at, str) or not verified_at.strip()
    ):
        raise ValueError("human_fact_verification_missing")
    facts = [ProfileFact(
        id=entry.id,
        topic=entry.topic,
        text=entry.text,
        handling="answerable" if entry.id in confirmed_ids else "needs_human",
        kind=entry.kind,
        source_revision=source_revision,
        source="human_confirmed" if entry.id in confirmed_ids else None,
        verified_at=verified_at if entry.id in confirmed_ids else None,
        section=entry.section,
        order=entry.order,
    ) for entry in data.entries]
    # Profile owns the canonical contact-data and duplicate-id rejection contract.
    Profile.model_validate({
        "schema_version": 1,
        "source": {"kind": "fact_list_markdown", "revision": source_revision},
        "identity": {
            "disclosure": "虚构示例代聊", "first_reply_order": "answer_then_disclose",
        },
        "keeps_contact": False,
        "facts": facts,
    })
    return facts


def diff_resume_data(old: ResumeData, new: ResumeData) -> ResumeDataDiff:
    """按条目 ID 比较两份快照，并保留各类别在输入中的顺序。"""

    old_by_id = {entry.id: entry for entry in old.entries}
    new_by_id = {entry.id: entry for entry in new.entries}
    fields = ("topic", "text", "section", "order", "kind")
    added = tuple(entry.id for entry in new.entries if entry.id not in old_by_id)
    updated = tuple(
        entry.id for entry in new.entries
        if entry.id in old_by_id
        and any(getattr(old_by_id[entry.id], field) != getattr(entry, field) for field in fields)
    )
    removed = tuple(entry.id for entry in old.entries if entry.id not in new_by_id)
    unchanged = tuple(
        entry.id for entry in new.entries
        if entry.id in old_by_id and entry.id not in updated
    )
    return ResumeDataDiff(added, updated, removed, unchanged)


def apply_resume_data(
    profile: Profile,
    old_data: ResumeData,
    new_data: ResumeData,
    *,
    confirmed_ids: set[str] | frozenset[str],
    verified_at: str | None = None,
    preserved_ids: set[str] | frozenset[str] = frozenset(),
) -> Profile:
    """按旧、新快照更新画像；只退役旧快照中明确移除的条目 ID，并原样保留指定既有事实。"""

    revision = profile.source.revision + 1
    converted = facts_from_resume_data(
        new_data,
        confirmed_ids=confirmed_ids,
        source_revision=revision,
        verified_at=verified_at,
    )
    old_ids = {entry.id for entry in old_data.entries}
    new_ids = {entry.id for entry in new_data.entries}
    retired_ids = old_ids - new_ids
    if preserved_ids & retired_ids:
        raise ValueError("resume_preserve_conflict")
    replacements = {fact.id: fact for fact in converted}
    result: list[ProfileFact] = []
    emitted: set[str] = set()
    for fact in profile.facts:
        if fact.id in retired_ids:
            result.append(fact.model_copy(update={
                "handling": "internal_only", "source_revision": revision,
            }))
            emitted.add(fact.id)
        elif fact.id in replacements and fact.id not in preserved_ids:
            result.append(replacements[fact.id])
            emitted.add(fact.id)
        else:
            result.append(fact)
            emitted.add(fact.id)
    result.extend(fact for fact in converted if fact.id not in emitted)
    if len(result) > 500:
        raise ValueError("profile_fact_limit_exceeded")
    return Profile.model_validate({
        **profile.model_dump(),
        "source": {**profile.source.model_dump(), "revision": revision},
        "facts": result,
    })


def supplement_questions(
    missing_keys: list[str] | tuple[str, ...],
    *,
    profile: Profile | None = None,
) -> tuple[SupplementQuestion, ...]:
    """为有效缺失事实键生成去重问题，并过滤已有可答非指针事实。"""

    questions = {
        "years_experience": (
            "请说明相关工作经验几年，可按起止时间和代表工作计算；如有中断请注明。",
            "experience", "例如：相关经验 5 年（2021-2026），主要负责后端服务。",
        ),
        "salary_expectation": (
            "期望薪资范围和口径是什么（税前/税后、月薪/年薪）？也可只给下限，或暂留待人工确认。",
            "other", "例如：税前月薪 25-30k；或暂不提供，留待人工。",
        ),
        "interview_availability": (
            "可面试的日期/时段是什么？请注明时区，并说明需要提前多久预约。",
            "other", "例如：北京时间工作日 18:30 后，需提前 1 天预约。",
        ),
    }
    existing = {
        fact.id for fact in profile.facts
        if fact.handling == "answerable" and not _is_pointer_fact(fact.text)
    } if profile is not None else set()
    validate_id = TypeAdapter(FactId)
    result: list[SupplementQuestion] = []
    seen: set[str] = set()
    for raw_key in missing_keys:
        try:
            key = validate_id.validate_python(raw_key, strict=True)
        except (ValidationError, TypeError):
            continue
        if key in seen or key in existing:
            continue
        seen.add(key)
        if key in questions:
            question, section, example = questions[key]
        else:
            question = f"HR 追问了 {key}，请用一句可直接引用的事实回答，并说明依据与时间范围。"
            section, example = "other", "例如：用一句事实回答，并注明依据和时间范围。"
        result.append(SupplementQuestion(
            fact_id=key, question=question, section=section, example_format=example,
        ))
    return tuple(result)


__all__ = [
    "ResumeData", "ResumeDataDiff", "ResumeEntry", "SupplementQuestion",
    "apply_resume_data", "diff_resume_data", "facts_from_resume_data",
    "resume_data_from_profile", "supplement_questions",
]
