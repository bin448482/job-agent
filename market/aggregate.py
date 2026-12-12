"""对已校验的岗位抽取执行可复算的需求、趋势和缺口统计。"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from itertools import combinations
from typing import Literal, Mapping, Sequence

from llm.market_extract import JobExtraction, ProfileTagMap


@dataclass(frozen=True)
class TagDemand:
    """保存一个标签在样本池中的岗位数、must/nice 数和占比。"""

    tag: str
    job_count: int
    must_count: int
    nice_count: int
    share: float


@dataclass(frozen=True)
class TagCooccurrence:
    """保存两个标签在同一 JD 中共同出现的岗位数。"""

    tags: tuple[str, str]
    job_count: int


@dataclass(frozen=True)
class TimeBucket:
    """保存自然月岗位数及达到展示门槛的标签计数。"""

    bucket: str
    jobs: int
    tags: tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class TimeBucketResult:
    """表示时间桶统计结果及未满足时的稳定原因码。"""

    status: Literal["ok", "insufficient"]
    reasons: tuple[str, ...]
    buckets: tuple[TimeBucket, ...]
    tags: tuple[str, ...]


EvidenceLevel = Literal["strong", "partial", "none"]


@dataclass(frozen=True)
class GapItem:
    """保存标签需求、画像证据级别、优先级和确定性建议。"""

    tag: str
    job_count: int
    demand: Literal["high", "medium", "low"]
    evidence: EvidenceLevel
    priority: Literal["P0", "P1", "P2"]
    action: str


def _job_tag_types(extraction: JobExtraction) -> dict[str, set[str]]:
    """折叠单个 JD 内重复标签，同时保留出现过的要求类型。"""

    result: dict[str, set[str]] = defaultdict(set)
    for requirement in extraction.requirements:
        result[requirement.tag].add(requirement.type)
    for types in result.values():
        if "must" in types:
            types.discard("nice")
    return result


def _unique_jobs(extractions: Sequence[JobExtraction]) -> tuple[JobExtraction, ...]:
    """按职位 ID 保留首次出现的抽取，避免重复输入膨胀统计。"""

    seen: set[int] = set()
    unique: list[JobExtraction] = []
    for extraction in extractions:
        if extraction.job_id not in seen:
            seen.add(extraction.job_id)
            unique.append(extraction)
    return tuple(unique)


def aggregate_tags(extractions: Sequence[JobExtraction], total_jobs: int) -> tuple[TagDemand, ...]:
    """按职位去重统计标签频率和 must/nice 出现数。"""

    counts: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    for extraction in _unique_jobs(extractions):
        for tag, types in _job_tag_types(extraction).items():
            counts[tag][0] += 1
            counts[tag][1] += "must" in types
            counts[tag][2] += "nice" in types
    denominator = max(0, total_jobs)
    return tuple(
        TagDemand(tag, values[0], values[1], values[2], values[0] / denominator if denominator else 0.0)
        for tag, values in sorted(counts.items(), key=lambda item: (-item[1][0], item[0]))
    )


def cooccurrence(extractions: Sequence[JobExtraction], top_n: int = 10) -> tuple[TagCooccurrence, ...]:
    """统计同一职位中两两共同出现的标签并按计数排序。"""

    counts: Counter[tuple[str, str]] = Counter()
    for extraction in _unique_jobs(extractions):
        tags = sorted(_job_tag_types(extraction))
        counts.update(combinations(tags, 2))
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return tuple(TagCooccurrence(pair, count) for pair, count in ordered[:max(0, top_n)])


def demand_level(job_count: int, total_jobs: int) -> Literal["high", "medium", "low"]:
    """按设计文档的样本量相关阈值确定需求级别。"""

    if total_jobs <= 0:
        return "low"
    if job_count >= max(5, math.ceil(0.15 * total_jobs)):
        return "high"
    if job_count >= max(3, math.ceil(0.08 * total_jobs)):
        return "medium"
    return "low"


def _month(value: str) -> str | None:
    """将 ISO 时间戳解析为自然月，非法或空值返回 None。"""

    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).strftime("%Y-%m")
    except (AttributeError, TypeError, ValueError):
        return None


def time_bucket_stats(
    extractions: Sequence[JobExtraction],
    job_times: Mapping[int, str],
    *,
    min_buckets: int = 3,
    min_jobs_per_bucket: int = 20,
    min_tag_mentions: int = 5,
) -> TimeBucketResult:
    """按 first_seen_at 自然月统计需求，门槛不足时不给方向数据。"""

    monthly_jobs: dict[str, set[int]] = defaultdict(set)
    monthly_tags: dict[str, Counter[str]] = defaultdict(Counter)
    for extraction in _unique_jobs(extractions):
        bucket = _month(job_times.get(extraction.job_id))
        if bucket is None:
            continue
        monthly_jobs[bucket].add(extraction.job_id)
        monthly_tags[bucket].update(_job_tag_types(extraction).keys())
    month_names = sorted(monthly_jobs)
    reasons: list[str] = []
    if len(month_names) < min_buckets:
        reasons.append("insufficient_buckets")
    if any(len(monthly_jobs[name]) < min_jobs_per_bucket for name in month_names):
        reasons.append("insufficient_jobs_per_bucket")
    candidate_tags = sorted({tag for counts in monthly_tags.values() for tag in counts})
    eligible_tags = [
        tag for tag in candidate_tags
        if all(monthly_tags[name][tag] >= min_tag_mentions for name in month_names)
    ]
    if candidate_tags and len(eligible_tags) != len(candidate_tags):
        reasons.append("insufficient_tag_mentions")
    if reasons:
        return TimeBucketResult("insufficient", tuple(reasons), (), ())
    buckets = tuple(
        TimeBucket(name, len(monthly_jobs[name]), tuple((tag, monthly_tags[name][tag]) for tag in eligible_tags))
        for name in month_names
    )
    return TimeBucketResult("ok", (), buckets, tuple(eligible_tags))


def gap_matrix(demands: Sequence[TagDemand], profile_map: ProfileTagMap) -> tuple[GapItem, ...]:
    """按需求级别和画像证据生成确定性 P0/P1/P2 缺口矩阵。"""

    total_jobs = next(
        (round(item.job_count / item.share) for item in demands if item.job_count > 0 and item.share > 0),
        0,
    )
    evidence_by_tag = {item.tag: item.strength for item in profile_map.tags}
    items: list[GapItem] = []
    for item in demands:
        demand = demand_level(item.job_count, total_jobs)
        evidence: EvidenceLevel = evidence_by_tag.get(item.tag, "none")
        if demand == "high" and evidence == "none":
            priority, action = "P0", "优先补强"
        elif (demand == "high" and evidence == "partial") or (demand == "medium" and evidence == "none"):
            priority, action = "P1", "补强或简历突出，视现有证据"
        else:
            priority = "P2"
            action = "暂不投入；若证据强且需求不低，可在简历中保留"
        items.append(GapItem(item.tag, item.job_count, demand, evidence, priority, action))
    rank = {"P0": 0, "P1": 1, "P2": 2}
    return tuple(sorted(items, key=lambda item: (rank[item.priority], -item.job_count, item.tag)))


__all__ = [
    "EvidenceLevel", "GapItem", "TagCooccurrence", "TagDemand", "TimeBucket", "TimeBucketResult",
    "aggregate_tags", "cooccurrence", "demand_level", "gap_matrix", "time_bucket_stats",
]
