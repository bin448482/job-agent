"""将市场统计和画像证据确定性渲染为 Markdown 报告。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from llm.market_extract import JobExtraction, ProfileTagMap
from .aggregate import GapItem, TagCooccurrence, TagDemand, TimeBucketResult
from .corpus import CorpusResult


def _escape(value: object) -> str:
    """转义 Markdown 表格单元格中的分隔符和换行。"""

    return str(value).replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _filters(corpus: CorpusResult) -> str:
    """按固定顺序描述语料筛选条件。"""

    filters = corpus.filters
    values = []
    if filters.title_contains:
        values.append("标题包含：" + "、".join(filters.title_contains))
    if filters.platform:
        values.append("平台：" + filters.platform)
    if filters.since:
        values.append("开始：" + filters.since)
    if filters.until:
        values.append("结束：" + filters.until)
    if filters.location_contains:
        values.append("地域包含：" + filters.location_contains)
    if filters.max_jobs is not None:
        values.append(f"最多职位：{filters.max_jobs}")
    return "；".join(values) if values else "未指定额外筛选"


def _table(headers: Sequence[str], rows: Sequence[Sequence[object]]) -> list[str]:
    """渲染已转义的 Markdown 表格。"""

    lines = ["| " + " | ".join(_escape(item) for item in headers) + " |",
             "| " + " | ".join("---" for _ in headers) + " |"]
    lines.extend("| " + " | ".join(_escape(item) for item in row) + " |" for row in rows)
    return lines


def render_market_report(
    corpus: CorpusResult,
    stats: Mapping[str, Any],
    gaps: Sequence[GapItem],
    profile_tags: ProfileTagMap,
    *,
    top_n: int = 15,
    fact_topics: Mapping[str, str] | None = None,
    mapping_source: str = "fresh",
) -> str:
    """将语料、聚合结果及缺口矩阵渲染为稳定的 0–8 节市场报告。"""

    top_n = max(0, top_n)
    tags: Sequence[TagDemand] = tuple(sorted(stats.get("tags", ()), key=lambda item: (-item.job_count, item.tag)))
    pairs: Sequence[TagCooccurrence] = tuple(sorted(stats.get("cooccurrence", ()), key=lambda item: (-item.job_count, item.tags)))
    trends: TimeBucketResult | None = stats.get("time_buckets")
    profile_by_tag = {item.tag: item for item in profile_tags.tags}
    fact_topics = fact_topics or {}
    extraction = stats.get("extraction", {})
    succeeded = extraction.get("succeeded", corpus.jobs_used - extraction.get("failed_jobs", 0))
    failed_jobs = extraction.get("failed_jobs", 0)
    error_codes = extraction.get("error_codes", ())
    lines = ["# 样本池岗位需求与个人差距报告", "", "## 0. 样本说明",
             f"- 样本池：{_escape(_filters(corpus))}",
             f"- 画像映射：{'缓存命中' if mapping_source == 'cache' else '本次生成'}；profile revision {profile_tags.profile_revision}；词表 {profile_tags.taxonomy_version}",
             f"- 条数：采集 {corpus.jobs_total}，语料使用 {corpus.jobs_used}，抽取成功 {succeeded}，抽取失败 {failed_jobs}，空文本 {corpus.jobs_empty_text}，去重 {corpus.duplicates_removed}",
             f"- 占比口径：标签占比分母为语料使用数 {corpus.jobs_used}；抽取失败条目不计入标签出现次数，但仍保留在语料分母中。",
             "- 抽取失败错误码：" + (_escape("、".join(error_codes)) if error_codes else "无"),
             f"- 时间跨度：{_escape(corpus.time_span.get('start') or '未知')} 至 {_escape(corpus.time_span.get('end') or '未知')}",
             "- 平台：" + (_escape("、".join(f"{name}（{count}）" for name, count in sorted(corpus.platforms.items())) or "未知")),
             "- 筛选条件：" + _escape(_filters(corpus)),
             "- 局限：仅代表已采集样本，不代表全市场；没有投递或面试结果数据。", "", "## 1. 需求分布"]
    lines.extend(_table(("标签", "出现岗位数", "占比", "must", "nice"), [
        (item.tag, item.job_count, f"{item.share:.1%}", item.must_count, item.nice_count)
        for item in tags[:top_n]
    ]))
    lines.extend(("", "## 2. 常见组合"))
    lines.extend(_table(("组合", "共同出现岗位数"), [(" + ".join(item.tags), item.job_count) for item in pairs[:top_n]]))
    lines.extend(("", "## 3. 时间变化"))
    lines.append(f"时间桶只统计抽取成功的岗位；本次有 {failed_jobs} 条抽取失败记录未参与趋势计算。")
    if trends is not None and trends.status == "ok":
        trend_rows = [(bucket.bucket, bucket.jobs, *(dict(bucket.tags).get(tag, 0) for tag in trends.tags)) for bucket in trends.buckets]
        lines.extend(_table(("月份", "职位数", *trends.tags), trend_rows))
    else:
        reasons = trends.reasons if trends is not None else ("time_statistics_not_available",)
        lines.append("样本不足；原因：" + ("、".join(_escape(reason) for reason in reasons) or "未达到趋势门槛。"))
    lines.extend(("", "## 4. 薪资 / 级别 / 领域"))
    salary = stats.get("salary")
    if isinstance(salary, Mapping) and salary.get("status") == "ok":
        lines.extend(_table(("统计项", "可解析样本", "区间"), [("薪资", salary.get("sample", 0), salary.get("range", ""))]))
    else:
        lines.append("薪资统计未启用；级别与领域仅在程序聚合结果提供且样本达到门槛时展示。")
    for key, title in (("seniority", "级别"), ("domain", "领域")):
        values = stats.get(key)
        if isinstance(values, Sequence) and values:
            lines.append("")
            lines.extend(_table((title, "职位数"), [(name, count) for name, count in values[:top_n]]))
        else:
            lines.append("")
            lines.append(f"{title}：样本不足或未启用。")
    lines.extend(("", "## 5. 你的位置", "| | 需求高频 | 需求低频 |", "|---|---|---|"))
    buckets: dict[tuple[str, str], list[str]] = {(e, d): [] for e in ("画像缺失/薄弱", "画像已有") for d in ("需求高频", "需求低频")}
    for item in gaps:
        evidence_group = "画像已有" if item.evidence == "strong" else "画像缺失/薄弱"
        demand_group = "需求高频" if item.demand == "high" else "需求低频"
        buckets[(evidence_group, demand_group)].append(item.tag)
    for evidence in ("画像缺失/薄弱", "画像已有"):
        lines.append(f"| {evidence} | {_escape('、'.join(buckets[(evidence, '需求高频')]) or '—')} | {_escape('、'.join(buckets[(evidence, '需求低频')]) or '—')} |")
    lines.extend(("", "| 标签 | 需求级别 | 你的证据 | 说明 |", "|---|---|---|---|"))
    for item in gaps:
        lines.append("| " + " | ".join(_escape(value) for value in (
            item.tag, item.demand, item.evidence, f"{item.job_count} 个职位"
        )) + " |")
    lines.extend(("", "## 6. 优先补强"))
    lines.extend(_table(("优先级", "标签", "需求", "你的证据", "建议动作"), [
        (item.priority, item.tag, item.demand, item.evidence, item.action) for item in gaps
    ]))
    lines.extend(("", "## 7. 简历调整方向"))
    resume_rows = []
    for item in gaps:
        mapped = profile_by_tag.get(item.tag)
        if item.evidence == "strong" and item.demand in {"high", "medium"} and mapped:
            references = [f"{fact_topics[fact_id]}（{fact_id}）" if fact_topics.get(fact_id) else fact_id
                          for fact_id in mapped.fact_ids]
            resume_rows.append((item.tag, "、".join(references)))
    if resume_rows:
        lines.extend(_table(("可突出标签", "事实主题与 ID"), resume_rows))
    else:
        lines.append("没有可基于现有高需求强证据标签生成的简历调整方向。")
    lines.extend(("", "## 8. 局限与下一步",
                  "本报告只描述当前筛选到的已采集岗位样本；标签质量受词表与抽取覆盖影响。可补充更多目标岗位样本，并通过 resume-interview 确认事实后再调整简历。", ""))
    return "\n".join(lines)


def render_single_job_report(extraction: JobExtraction, profile_map: ProfileTagMap, job: object) -> str:
    """按单个 JD 的要求、画像证据 ID 与技能建议生成不含市场统计的报告。"""

    mapped = {item.tag: item for item in profile_map.tags}
    job_title = getattr(job, "title", None) or "未命名岗位"
    lines = ["# 单个岗位要求与画像证据", "", f"岗位：{_escape(job_title)}", "", "## JD 要求清单"]
    lines.extend(_table(("标签", "要求类型", "JD 原文证据"), [
        (item.tag, item.type, item.evidence_quote) for item in extraction.requirements
    ]))
    lines.extend(("", "## 逐条证据映射"))
    evidence_rows = []
    for requirement in extraction.requirements:
        profile_item = mapped.get(requirement.tag)
        evidence_rows.append((requirement.tag, profile_item.strength if profile_item else "none",
                              "、".join(profile_item.fact_ids) if profile_item else "无可引用事实"))
    lines.extend(_table(("岗位标签", "画像证据", "引用事实 ID"), evidence_rows))
    lines.extend(("", "## 简历调整方向"))
    resume_rows = [(tag, "、".join(item.fact_ids)) for tag, item in mapped.items() if item.strength == "strong"]
    lines.extend(_table(("标签", "引用事实 ID"), resume_rows) if resume_rows else ["当前没有 strong 证据可供简历突出。"])
    lines.extend(("", "## 技能建议"))
    advice = []
    for requirement in extraction.requirements:
        profile_item = mapped.get(requirement.tag)
        strength = profile_item.strength if profile_item else "none"
        suggestion = {"none": "可评估是否需要补充相关技能证据", "partial": "核实并补充已有相关事实", "strong": "结合现有事实突出相关能力"}[strength]
        advice.append((requirement.tag, strength, suggestion))
    lines.extend(_table(("技能标签", "证据级别", "建议"), advice))
    lines.append("")
    return "\n".join(lines)


__all__ = ["render_market_report", "render_single_job_report"]
