"""为岗位需求和可答画像事实提供受限的结构化标签抽取。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from typing import Annotated

from pydantic import Field

from config.settings import Settings
from market.taxonomy import Taxonomy

from .client import request_json
from .preflight import validate_prompt_file
from .resume_data import ResumeEntry
from .schemas import StrictModel

_PROMPT_DIRECTORY = Path(__file__).resolve().parent / "prompts"
_MAX_JD_CHARS = 12_000


class MarketRequirementOutput(StrictModel):
    """描述模型从 JD 提取的一条候选要求。"""

    tag: str = Field(min_length=1, max_length=100)
    type: Literal["must", "nice"]
    evidence_quote: str = Field(min_length=1, max_length=500)


class JobExtractionOutput(StrictModel):
    """限制单条 JD 的语义抽取结果，不包含程序生成的标识。"""

    requirements: list[MarketRequirementOutput] = Field(max_length=40)
    years_experience: int | None = Field(default=None, ge=0, le=60)
    education: str | None = Field(default=None, max_length=50)
    role_family: str | None = Field(default=None, max_length=50)
    seniority: str | None = Field(default=None, max_length=50)
    domain: str | None = Field(default=None, max_length=50)
    unmapped: list[Annotated[str, Field(max_length=200)]] = Field(default_factory=list, max_length=20)


class JobExtraction(StrictModel):
    """保存校验后、可复算的单职位抽取结果。"""

    job_id: int = Field(gt=0)
    jd_hash: str
    taxonomy_version: str
    requirements: list[MarketRequirementOutput] = Field(max_length=40)
    years_experience: int | None = Field(default=None, ge=0, le=60)
    education: str | None = Field(default=None, max_length=50)
    role_family: str | None = Field(default=None, max_length=50)
    seniority: str | None = Field(default=None, max_length=50)
    domain: str | None = Field(default=None, max_length=50)
    unmapped: list[Annotated[str, Field(max_length=200)]] = Field(default_factory=list, max_length=20)


class ProfileTagOutput(StrictModel):
    """描述一条画像标签映射及其来源事实。"""

    tag: str = Field(min_length=1, max_length=100)
    fact_ids: list[str] = Field(min_length=1, max_length=10)
    strength: Literal["strong", "partial"]


class ProfileTagMapOutput(StrictModel):
    """限制模型输出的画像标签映射数量。"""

    tags: list[ProfileTagOutput] = Field(max_length=100)


class ProfileTag(StrictModel):
    """保存归一后的画像标签及支撑事实 ID。"""

    tag: str
    fact_ids: list[str] = Field(min_length=1, max_length=500)
    strength: Literal["strong", "partial"]


class ProfileTagMap(StrictModel):
    """保存绑定画像修订号和 taxonomy 版本的映射结果。"""

    profile_revision: int = Field(ge=0)
    taxonomy_version: str
    tags: list[ProfileTag] = Field(max_length=100)


class _TaxonomyPromptTag(StrictModel):
    """提供单个规范标签及其可用类别、别名。"""

    tag: str
    category: str
    aliases: list[str]


class _JobRequest(StrictModel):
    """封装单次岗位抽取请求输入。"""

    jd_text: str
    taxonomy_version: str
    tags: list["_TaxonomyPromptTag"]


class _ProfileFactInput(StrictModel):
    """仅传入画像交换条目的事实键、主题和事实文本。"""

    fact_id: str
    topic: str
    text: str


class _ProfileRequest(StrictModel):
    """封装画像事实映射请求输入。"""

    taxonomy_version: str
    entries: list[_ProfileFactInput]
    tags: list["_TaxonomyPromptTag"]


@dataclass(frozen=True)
class JobExtractionResult:
    """返回经过引用与标签校验的岗位抽取或稳定错误码。"""

    extraction: JobExtraction | None = None
    filtered_count: int = 0
    error_code: str | None = None


@dataclass(frozen=True)
class ProfileTagMapResult:
    """返回经过事实键校验的画像映射或稳定错误码。"""

    mapping: ProfileTagMap | None = None
    filtered_count: int = 0
    error_code: str | None = None


def jd_hash(text: str) -> str:
    """按原始 UTF-8 文本计算稳定 SHA-256 标识。"""

    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def extraction_cache_key(job_id: int, digest: str, taxonomy_version: str) -> str:
    """组合职位、JD 内容哈希和词表版本生成可复现缓存键。"""

    return f"job:{job_id}:{digest}:{taxonomy_version}"


def profile_tag_map_cache_key(profile_revision: int, taxonomy_version: str, entries: Any) -> str:
    """按画像版本、词表版本及事实内容生成确定性的映射缓存键。"""

    normalized = []
    for entry in entries:
        if isinstance(entry, dict):
            value = entry
        else:
            value = {name: getattr(entry, name) for name in ("id", "section", "topic", "text", "kind", "order")}
        normalized.append({name: value.get(name) for name in ("id", "section", "topic", "text", "kind", "order")})
    normalized.sort(key=lambda item: item["id"])
    encoded = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()
    return f"profile:{profile_revision}:{taxonomy_version}:sha256:{digest}"


def _normalize_whitespace(text: str) -> str:
    """折叠连续空白，供引用子串验证使用。"""

    return " ".join(text.split())


def _prompt_path(prompt_dir: str | Path | None, name: str) -> Path:
    """按调用方覆盖目录或内置提示词目录定位系统提示词。"""

    root = Path(prompt_dir) if prompt_dir is not None else _PROMPT_DIRECTORY
    return root / name / "system.md"


def _taxonomy_prompt_tags(taxonomy: Taxonomy) -> list[_TaxonomyPromptTag]:
    """生成只含规范标签、类别与别名的有序提示词词表。"""

    return [
        _TaxonomyPromptTag(tag=tag.tag, category=tag.category, aliases=list(tag.aliases))
        for tag in taxonomy.tags
    ]


def extract_job_requirements(
    settings: Settings,
    job_id: int,
    jd_text: str,
    taxonomy: Taxonomy,
    *,
    transport: Any = None,
    prompt_dir: str | Path | None = None,
) -> JobExtractionResult:
    """抽取职位要求，并按词表与 JD 原文逐条过滤模型结果。"""

    prompt = validate_prompt_file(_prompt_path(prompt_dir, "market_extract"))
    if not prompt.valid:
        return JobExtractionResult(error_code=prompt.error_code or "llm_prompt_invalid")
    if isinstance(job_id, bool) or not isinstance(job_id, int) or job_id <= 0 or not isinstance(jd_text, str) or not jd_text.strip():
        return JobExtractionResult(error_code="input_invalid")
    original = jd_text[:_MAX_JD_CHARS]
    try:
        payload = _JobRequest(
            jd_text=original,
            taxonomy_version=taxonomy.version,
            tags=_taxonomy_prompt_tags(taxonomy),
        )
    except Exception:
        return JobExtractionResult(error_code="input_invalid")
    call = request_json(
        settings, prompt.text or "", payload,
        response_schema=JobExtractionOutput, transport=transport,
        include_task_in_input=True, stage="market_extract",
    )
    if call.error_code:
        return JobExtractionResult(error_code=call.error_code)
    try:
        output = JobExtractionOutput.model_validate(call.value)
    except Exception:
        return JobExtractionResult(error_code="market_extract_invalid")

    normalized_jd = _normalize_whitespace(original)
    kept: dict[str, MarketRequirementOutput] = {}
    unmapped = list(output.unmapped[:20])
    filtered = 0
    for item in output.requirements:
        normalized_tag = taxonomy.normalize(item.tag)
        quote = _normalize_whitespace(item.evidence_quote)
        if normalized_tag is None:
            filtered += 1
            if len(unmapped) < 20:
                unmapped.append(f"{item.tag}: {quote}"[:200])
            continue
        if not quote or quote not in normalized_jd:
            filtered += 1
            continue
        normalized_item = MarketRequirementOutput(
            tag=normalized_tag, type=item.type, evidence_quote=quote,
        )
        previous = kept.get(normalized_tag)
        if previous is None:
            kept[normalized_tag] = normalized_item
        elif previous.type == "nice" and item.type == "must":
            kept[normalized_tag] = MarketRequirementOutput(
                tag=normalized_tag, type="must", evidence_quote=previous.evidence_quote,
            )
    extraction = JobExtraction(
        job_id=job_id,
        jd_hash=jd_hash(jd_text),
        taxonomy_version=taxonomy.version,
        requirements=list(kept.values()),
        years_experience=output.years_experience,
        education=output.education,
        role_family=output.role_family,
        seniority=output.seniority,
        domain=output.domain,
        unmapped=unmapped[:20],
    )
    return JobExtractionResult(extraction=extraction, filtered_count=filtered)


def map_profile_tags(
    settings: Settings,
    profile_revision: int,
    entries: Any,
    taxonomy: Taxonomy,
    *,
    transport: Any = None,
    prompt_dir: str | Path | None = None,
) -> ProfileTagMapResult:
    """把程序投影的可答画像事实映射到词表标签并校验来源 ID。"""

    prompt = validate_prompt_file(_prompt_path(prompt_dir, "profile_tag_map"))
    if not prompt.valid:
        return ProfileTagMapResult(error_code=prompt.error_code or "llm_prompt_invalid")
    if isinstance(profile_revision, bool) or not isinstance(profile_revision, int) or profile_revision < 0:
        return ProfileTagMapResult(error_code="input_invalid")
    try:
        entry_list = list(entries)
        if any(not isinstance(entry, ResumeEntry) for entry in entry_list):
            raise ValueError("entry_invalid")
        ids = [entry.id for entry in entry_list]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate_fact_id")
        payload = _ProfileRequest(
            taxonomy_version=taxonomy.version,
            entries=[_ProfileFactInput(fact_id=entry.id, topic=entry.topic, text=entry.text) for entry in entry_list],
            tags=_taxonomy_prompt_tags(taxonomy),
        )
    except Exception:
        return ProfileTagMapResult(error_code="input_invalid")
    call = request_json(
        settings, prompt.text or "", payload,
        response_schema=ProfileTagMapOutput, transport=transport,
        include_task_in_input=True, stage="profile_tag_map",
    )
    if call.error_code:
        return ProfileTagMapResult(error_code=call.error_code)
    try:
        output = ProfileTagMapOutput.model_validate(call.value)
    except Exception:
        return ProfileTagMapResult(error_code="profile_tag_map_invalid")

    input_ids = set(ids)
    if any(fact_id not in input_ids for item in output.tags for fact_id in item.fact_ids):
        return ProfileTagMapResult(error_code="profile_tag_map_invalid")
    mapped: dict[str, tuple[list[str], Literal["strong", "partial"]]] = {}
    filtered = 0
    for item in output.tags:
        tag = taxonomy.normalize(item.tag)
        if tag is None:
            filtered += 1
            continue
        fact_ids, strength = mapped.setdefault(tag, ([], "partial"))
        for fact_id in item.fact_ids:
            if fact_id not in fact_ids:
                fact_ids.append(fact_id)
        mapped[tag] = (fact_ids, "strong" if strength == "strong" or item.strength == "strong" else "partial")
    result = ProfileTagMap(
        profile_revision=profile_revision,
        taxonomy_version=taxonomy.version,
        tags=[ProfileTag(tag=tag, fact_ids=fact_ids, strength=strength) for tag, (fact_ids, strength) in mapped.items()],
    )
    return ProfileTagMapResult(mapping=result, filtered_count=filtered)


__all__ = [
    "JobExtraction", "JobExtractionOutput", "JobExtractionResult", "MarketRequirementOutput",
    "ProfileTag", "ProfileTagMap", "ProfileTagMapOutput", "ProfileTagMapResult",
    "ProfileTagOutput", "extract_job_requirements", "extraction_cache_key", "jd_hash",
    "map_profile_tags", "profile_tag_map_cache_key",
]
