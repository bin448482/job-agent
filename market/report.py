"""将市场统计和画像证据确定性渲染为 Markdown 与自包含 HTML 报告。"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from html import escape as _html_escape
from html.parser import HTMLParser
from typing import Any

from llm.market_extract import JobExtraction, ProfileTagMap
from .aggregate import GapItem, TagCooccurrence, TagDemand, TimeBucketResult
from .corpus import CorpusResult

_PRIMARY_COLOR = "#2f6feb"
_SECONDARY_COLOR = "#9db8f7"
_EVIDENCE_ROWS = (("strong", "画像强证据", "#1f7a4d"),
                  ("partial", "部分证据", "#9a6700"),
                  ("none", "无证据", "#667085"))


def _escape(value: object) -> str:
    """转义 Markdown 表格单元格中的分隔符和换行。"""

    return str(value).replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _html(value: object) -> str:
    """转义 HTML 文本与属性值，避免标签名或正文注入报告结构。"""

    return _html_escape(str(value), quote=True)


def _glossary_entry(glossary: Mapping[str, Any] | None, tag: str) -> dict[str, str]:
    """读取标签展示释义；缺失或非法释义回退到规范标签。"""
    raw = glossary.get(tag, {}) if isinstance(glossary, Mapping) else {}
    label = raw.get("label_zh", "") if isinstance(raw, Mapping) else ""
    hint = raw.get("hint_zh", "") if isinstance(raw, Mapping) else ""
    return {"label_zh": label.strip() if isinstance(label, str) and label.strip() else tag,
            "hint_zh": hint.strip() if isinstance(hint, str) and hint.strip() else ""}


def _tag_display(tag: str, glossary: Mapping[str, Any] | None) -> str:
    """生成英文规范标签及可选中文显示名。"""
    label = _glossary_entry(glossary, tag)["label_zh"]
    return f"{tag}（{label}）" if label != tag else tag


def _tag_html(tag: str, glossary: Mapping[str, Any] | None) -> str:
    """输出转义后的英文标签和中文显示名。"""
    entry = _glossary_entry(glossary, tag)
    label = f'<span class="pair-label">（{_html(entry["label_zh"])}）</span>' if entry["label_zh"] != tag else ""
    return f'<span class="tag-en">{_html(tag)}</span>{label}'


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


def _html_table(headers: Sequence[str], rows: Sequence[Sequence[object]]) -> str:
    """渲染已转义的 HTML 表格。"""

    head = "".join(f"<th>{_html(item)}</th>" for item in headers)
    body = "".join("<tr>" + "".join(f"<td>{_html(cell)}</td>" for cell in row) + "</tr>" for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _top_values(values: object, top_n: int) -> list[Any]:
    """取级别或领域计数的前 N 项；缺失、空值或非法容器返回空列表。"""

    if isinstance(values, str) or not isinstance(values, Sequence) or not values:
        return []
    return list(values[:top_n])


def _derive(
    corpus: CorpusResult,
    stats: Mapping[str, Any],
    gaps: Sequence[GapItem],
    profile_tags: ProfileTagMap,
    *,
    top_n: int,
    fact_topics: Mapping[str, str],
) -> dict[str, Any]:
    """按固定规则排序和分组 Markdown 与 HTML 共用的数据视图。"""

    top_n = max(0, top_n)
    extraction = stats.get("extraction", {})
    failed_jobs = extraction.get("failed_jobs", 0)
    profile_by_tag = {item.tag: item for item in profile_tags.tags}
    resume_rows = []
    resume_items = []
    for item in gaps:
        mapped = profile_by_tag.get(item.tag)
        if item.evidence == "strong" and item.demand in {"high", "medium"} and mapped:
            references = [f"{fact_topics[fact_id]}（{fact_id}）" if fact_topics.get(fact_id) else fact_id
                          for fact_id in mapped.fact_ids]
            resume_rows.append((item.tag, "、".join(references)))
            resume_items.append((item.tag, tuple((fact_topics.get(fact_id) or "", fact_id)
                                                 for fact_id in mapped.fact_ids)))
    buckets: dict[tuple[str, str], list[str]] = {(evidence, demand): []
                                                 for evidence in ("画像缺失/薄弱", "画像已有")
                                                 for demand in ("需求高频", "需求低频")}
    for item in gaps:
        evidence_group = "画像已有" if item.evidence == "strong" else "画像缺失/薄弱"
        demand_group = "需求高频" if item.demand == "high" else "需求低频"
        buckets[(evidence_group, demand_group)].append(item.tag)
    return {
        "tags": tuple(sorted(stats.get("tags", ()), key=lambda item: (-item.job_count, item.tag)))[:top_n],
        "pairs": tuple(sorted(stats.get("cooccurrence", ()), key=lambda item: (-item.job_count, item.tags)))[:top_n],
        "trends": stats.get("time_buckets"),
        "salary": stats.get("salary"),
        "seniority": _top_values(stats.get("seniority"), top_n),
        "domain": _top_values(stats.get("domain"), top_n),
        "buckets": buckets,
        "resume_rows": tuple(resume_rows),
        "resume_items": tuple(resume_items),
        "succeeded": extraction.get("succeeded", corpus.jobs_used - failed_jobs),
        "failed_jobs": failed_jobs,
        "error_codes": tuple(extraction.get("error_codes", ())),
    }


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

    view = _derive(corpus, stats, gaps, profile_tags, top_n=top_n, fact_topics=fact_topics or {})
    tags: Sequence[TagDemand] = view["tags"]
    pairs: Sequence[TagCooccurrence] = view["pairs"]
    trends: TimeBucketResult | None = view["trends"]
    failed_jobs = view["failed_jobs"]
    error_codes = view["error_codes"]
    lines = ["# 样本池岗位需求与个人差距报告", "", "## 0. 样本说明",
             f"- 样本池：{_escape(_filters(corpus))}",
             f"- 画像映射：{'缓存命中' if mapping_source == 'cache' else '本次生成'}；profile revision {profile_tags.profile_revision}；词表 {profile_tags.taxonomy_version}",
             f"- 条数：采集 {corpus.jobs_total}，语料使用 {corpus.jobs_used}，抽取成功 {view['succeeded']}，抽取失败 {failed_jobs}，空文本 {corpus.jobs_empty_text}，去重 {corpus.duplicates_removed}",
             f"- 占比口径：标签占比分母为语料使用数 {corpus.jobs_used}；抽取失败条目不计入标签出现次数，但仍保留在语料分母中。",
             "- 抽取失败错误码：" + (_escape("、".join(error_codes)) if error_codes else "无"),
             f"- 时间跨度：{_escape(corpus.time_span.get('start') or '未知')} 至 {_escape(corpus.time_span.get('end') or '未知')}",
             "- 平台：" + (_escape("、".join(f"{name}（{count}）" for name, count in sorted(corpus.platforms.items())) or "未知")),
             "- 筛选条件：" + _escape(_filters(corpus)),
             "- 局限：仅代表已采集样本，不代表全市场；没有投递或面试结果数据。", "", "## 1. 需求分布"]
    lines.extend(_table(("标签", "出现岗位数", "占比", "must", "nice"), [
        (item.tag, item.job_count, f"{item.share:.1%}", item.must_count, item.nice_count)
        for item in tags
    ]))
    lines.extend(("", "## 2. 常见组合"))
    lines.extend(_table(("组合", "共同出现岗位数"), [(" + ".join(item.tags), item.job_count) for item in pairs]))
    lines.extend(("", "## 3. 时间变化"))
    lines.append(f"时间桶只统计抽取成功的岗位；本次有 {failed_jobs} 条抽取失败记录未参与趋势计算。")
    if trends is not None and trends.status == "ok":
        trend_rows = [(bucket.bucket, bucket.jobs, *(dict(bucket.tags).get(tag, 0) for tag in trends.tags)) for bucket in trends.buckets]
        lines.extend(_table(("月份", "职位数", *trends.tags), trend_rows))
    else:
        reasons = trends.reasons if trends is not None else ("time_statistics_not_available",)
        lines.append("样本不足；原因：" + ("、".join(_escape(reason) for reason in reasons) or "未达到趋势门槛。"))
    lines.extend(("", "## 4. 薪资 / 级别 / 领域"))
    salary = view["salary"]
    if isinstance(salary, Mapping) and salary.get("status") == "ok":
        lines.extend(_table(("统计项", "可解析样本", "区间"), [("薪资", salary.get("sample", 0), salary.get("range", ""))]))
    else:
        lines.append("薪资统计未启用；级别与领域仅在程序聚合结果提供且样本达到门槛时展示。")
    for key, title in (("seniority", "级别"), ("domain", "领域")):
        values = view[key]
        if values:
            lines.append("")
            lines.extend(_table((title, "职位数"), values))
        else:
            lines.append("")
            lines.append(f"{title}：样本不足或未启用。")
    lines.extend(("", "## 5. 你的位置", "| | 需求高频 | 需求低频 |", "|---|---|---|"))
    for evidence in ("画像缺失/薄弱", "画像已有"):
        lines.append(f"| {evidence} | {_escape('、'.join(view['buckets'][(evidence, '需求高频')]) or '—')} | {_escape('、'.join(view['buckets'][(evidence, '需求低频')]) or '—')} |")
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
    if view["resume_rows"]:
        lines.extend(_table(("可突出标签", "事实主题与 ID"), view["resume_rows"]))
    else:
        lines.append("没有可基于现有高需求强证据标签生成的简历调整方向。")
    lines.extend(("", "## 8. 局限与下一步",
                  "本报告只描述当前筛选到的已采集岗位样本；标签质量受词表与抽取覆盖影响。可补充更多目标岗位样本，并通过 resume-interview 确认事实后再调整简历。", ""))
    return "\n".join(lines)


def _svg_bar_chart(
    rows: Sequence[tuple[str, float, float, str]],
    *,
    aria: str,
    primary_label: str,
    secondary_label: str = "",
    width: int = 780,
    label_width: int = 176,
) -> str:
    """把 (名称, 主值, 次值, 备注) 渲染为内联 SVG 堆叠横向条形图。"""

    row_height = 26
    top = 34
    bottom = 30
    value_width = 96
    plot_left = label_width + 8
    plot_width = width - plot_left - value_width - 8
    height = top + row_height * max(1, len(rows)) + bottom
    max_total = max((primary + secondary for _, primary, secondary, _ in rows), default=0) or 1

    def scale(value: float) -> float:
        return plot_left + plot_width * value / max_total

    parts = [f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" aria-label="{_html(aria)}">']
    parts.append(f'<rect x="{plot_left}" y="8" width="10" height="10" fill="{_PRIMARY_COLOR}" />')
    parts.append(f'<text x="{plot_left + 16}" y="17" font-size="11" fill="#475467">{_html(primary_label)}</text>')
    if secondary_label:
        parts.append(f'<rect x="{plot_left + 76}" y="8" width="10" height="10" fill="{_SECONDARY_COLOR}" />')
        parts.append(f'<text x="{plot_left + 92}" y="17" font-size="11" fill="#475467">{_html(secondary_label)}</text>')
    for index in range(5):
        value = max_total * index / 4
        position = scale(value)
        parts.append(f'<line x1="{position:.1f}" y1="{top - 6}" x2="{position:.1f}" y2="{height - bottom + 4}" stroke="#eef0f3" stroke-width="1" />')
        parts.append(f'<text x="{position:.1f}" y="{height - 8}" font-size="10" text-anchor="middle" fill="#98a2b3">{value:.0f}</text>')
    for index, (label, primary, secondary, note) in enumerate(rows):
        center = top + row_height * index + row_height / 2
        bar_top = center - 8
        parts.append(f'<text x="{label_width - 8}" y="{center + 4:.1f}" font-size="12" text-anchor="end" fill="#344054">{_html(label)}</text>')
        if primary > 0:
            parts.append(f'<rect x="{plot_left:.1f}" y="{bar_top:.1f}" width="{max(1.0, scale(primary) - plot_left):.1f}" height="16" fill="{_PRIMARY_COLOR}" rx="2" />')
        if secondary > 0:
            start = scale(primary)
            parts.append(f'<rect x="{start:.1f}" y="{bar_top:.1f}" width="{max(1.0, scale(primary + secondary) - start):.1f}" height="16" fill="{_SECONDARY_COLOR}" rx="2" />')
        parts.append(f'<text x="{width - 8}" y="{center + 4:.1f}" font-size="11" text-anchor="end" fill="#475467">{_html(note)}</text>')
    parts.append("</svg>")
    return "".join(parts)


def _svg_evidence_matrix(gaps: Sequence[GapItem], *, jobs_used: int, width: int = 780) -> str:
    """按需求岗位数与画像证据级别绘制内联 SVG 散点矩阵，并标注高频门槛。"""

    row_height = 64
    top = 30
    left = 132
    right = 44
    height = top + row_height * len(_EVIDENCE_ROWS) + 30
    max_count = max((item.job_count for item in gaps), default=0) or 1
    threshold = max(5, math.ceil(0.15 * jobs_used)) if jobs_used > 0 else 5

    def scale(value: int) -> float:
        return left + (width - left - right) * min(value, max_count) / max_count

    parts = [f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" aria-label="需求岗位数与画像证据级别矩阵">']
    for index, (level, label, color) in enumerate(_EVIDENCE_ROWS):
        center = top + row_height * index + row_height / 2
        parts.append(f'<line x1="{left}" y1="{center + row_height / 2:.1f}" x2="{width - right}" y2="{center + row_height / 2:.1f}" stroke="#f1f3f5" stroke-width="1" />')
        parts.append(f'<text x="{left - 10}" y="{center + 4:.1f}" font-size="12" text-anchor="end" fill="{color}">{_html(label)}</text>')
        row_items = sorted((item for item in gaps if item.evidence == level), key=lambda item: -item.job_count)
        for position, item in enumerate(row_items):
            center_x = scale(item.job_count)
            center_y = center + (0, -15, 15, -28, 28)[position % 5]
            parts.append(f'<circle cx="{center_x:.1f}" cy="{center_y:.1f}" r="4" fill="{color}" />')
            anchor = "end" if center_x > width - right - 96 else "start"
            text_x = center_x - 8 if anchor == "end" else center_x + 8
            parts.append(f'<text x="{text_x:.1f}" y="{center_y + 4:.1f}" font-size="10" text-anchor="{anchor}" fill="#475467">{_html(item.tag)}</text>')
    position = scale(threshold)
    parts.append(f'<line x1="{position:.1f}" y1="{top - 6}" x2="{position:.1f}" y2="{height - 26:.1f}" stroke="#98a2b3" stroke-width="1" stroke-dasharray="4 3" />')
    parts.append(f'<text x="{position + 4:.1f}" y="{top - 12}" font-size="10" fill="#667085">高频门槛 {threshold}</text>')
    for value in sorted({0, max_count // 2, max_count}):
        parts.append(f'<text x="{scale(value):.1f}" y="{height - 8}" font-size="10" text-anchor="middle" fill="#98a2b3">{value}</text>')
    parts.append("</svg>")
    return "".join(parts)


def _html_style() -> str:
    """返回报告内联样式，保证单文件离线可读。"""

    return """
    :root{color-scheme:light;--ink:#172b4d;--muted:#667085;--line:#dfe4ea;--paper:#fff;
          --wash:#f3f6f9;--must:#315c9b;--nice:#a9bddb;--p0:#b42318;--p1:#9a6700;--p2:#667085}
    *{box-sizing:border-box}
    body{margin:0;padding:28px 16px;background:var(--wash);color:var(--ink);
         font:14px/1.65 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
    main{max-width:1000px;margin:0 auto;background:var(--paper);border:1px solid var(--line);padding:32px 38px}
    .eyebrow{color:var(--must);font-size:11px;font-weight:700;letter-spacing:.12em;margin:0 0 6px}
    h1{font-size:30px;line-height:1.25;margin:0 0 8px;color:var(--ink)}
    h2{font-size:19px;margin:30px 0 8px;padding-bottom:7px;border-bottom:1px solid var(--line)}
    p{margin:7px 0}.sub{color:var(--muted);font-size:14px;margin:0 0 18px}
    .conclusion{font-size:15px;font-weight:600;margin:10px 0 14px}
    table{border-collapse:collapse;width:100%;font-size:13px;margin:9px 0 4px}
    th,td{border:1px solid var(--line);padding:7px 9px;text-align:left;vertical-align:top}
    th{background:var(--wash);font-weight:650}tbody tr:nth-child(even){background:#fafbfd}
    .kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(118px,1fr));gap:10px;margin:12px 0}
    .kpi{border:1px solid var(--line);padding:10px 12px;background:#fbfcfd}
    .kpi b{display:block;font-size:20px;line-height:1.3}
    .kpi span{color:var(--muted);font-size:12px}
    figure{margin:0 0 14px}
    figcaption{color:var(--muted);font-size:12px;margin-top:4px}
    .matrix{display:grid;grid-template-columns:132px minmax(0,1fr) minmax(0,1fr);grid-template-rows:auto minmax(92px,1fr) minmax(92px,1fr);gap:8px;margin:12px 0}
    .qhead{color:var(--muted);font-size:12px;display:flex;align-items:center;padding:4px}
    .quad{border:1px solid var(--line);padding:10px 12px;font-size:12px;min-height:92px;background:#fbfcfd}
    .quad.hot{background:#fef3f2;border-color:#f5c2bd}
    .chip{display:inline-block;margin:2px 4px 2px 0;padding:2px 7px;background:#edf2f7;color:var(--ink);font-size:12px}
    ul{margin:8px 0;padding-left:20px}li{margin:2px 0}.muted{color:var(--muted)}
    .meta-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;margin:10px 0 0}
    .meta-item{border:1px solid var(--line);padding:8px 10px;overflow-wrap:anywhere}
    .meta-item b{display:block;font-size:11px;color:var(--muted);margin-bottom:2px}
    details{margin:8px 0;border-top:1px solid var(--line);padding-top:7px}
    summary{cursor:pointer;color:var(--must);font-weight:600}
    .pair-cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:10px;margin:12px 0}
    .pair-card{border:1px solid var(--line);padding:13px;background:#fbfcfd}
    .pair-jobs{font-size:22px;font-weight:700;color:var(--ink)}
    .pair-name{font-weight:700;overflow-wrap:anywhere}.pair-label{color:var(--muted);font-size:12px}
    .priority-links{border-left:3px solid var(--must);padding:8px 12px;background:var(--wash)}
    .priority-links ul{margin-bottom:0}.priority{font-weight:700}.priority.p0{color:var(--p0)}
    .priority.p1{color:var(--p1)}.priority.p2{color:var(--p2)}
    .tag-hint{color:var(--muted);font-size:11px}.tag-en{font-weight:600}.tag-notes{font-size:12px;margin:4px 0;padding-left:18px}
    @media(max-width:620px){body{padding:0}main{padding:22px 16px;border:0}h1{font-size:24px}.meta-grid{grid-template-columns:1fr}.matrix{grid-template-columns:92px minmax(0,1fr) minmax(0,1fr);gap:5px}.quad{padding:8px;min-height:80px}}
    @media print{body{padding:0;background:#fff}main{max-width:none;border:0;padding:0}.pair-card,.meta-item{break-inside:avoid}details{break-inside:avoid}}
    """


def render_market_report_html(
    corpus: CorpusResult,
    stats: Mapping[str, Any],
    gaps: Sequence[GapItem],
    profile_tags: ProfileTagMap,
    *,
    top_n: int = 15,
    fact_topics: Mapping[str, str] | None = None,
    mapping_source: str = "fresh",
    glossary: Mapping[str, Any] | None = None,
) -> str:
    """把同源市场统计渲染为带固定视觉系统的单文件 HTML。"""

    view = _derive(corpus, stats, gaps, profile_tags, top_n=top_n, fact_topics=fact_topics or {})
    tags: Sequence[TagDemand] = view["tags"]
    trends: TimeBucketResult | None = view["trends"]
    failed_jobs = view["failed_jobs"]
    error_codes = view["error_codes"]
    brief = build_report_brief(corpus, stats, gaps, profile_tags, top_n=top_n,
                               fact_topics=fact_topics, mapping_source=mapping_source, glossary=glossary)
    display = brief["display"]
    pair_insights = brief["pair_insights"]

    parts: list[str] = [
        "<!DOCTYPE html>",
        '<html lang="zh-CN">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        "<title>样本池岗位需求与个人差距报告</title>",
        f"<style>{_html_style()}</style>",
        "</head>",
        "<body><main>",
        '<p class="eyebrow">JOB SUPERVISOR · MARKET REPORT</p>',
        "<h1>样本池岗位需求与个人差距报告</h1>",
        f'<p class="sub">覆盖 {display["tag_count"]} 个标签、{display["pair_count"]} 组共同出现组合；语料使用 {brief["meta"]["jobs_used"]} 个岗位。</p>',
    ]

    kpis = [("采集", corpus.jobs_total), ("语料使用", corpus.jobs_used), ("抽取成功", view["succeeded"]),
            ("抽取失败", failed_jobs), ("空文本", corpus.jobs_empty_text), ("去重", corpus.duplicates_removed),
            ("P0", display["p0_count"]), ("P1", display["p1_count"]), ("P2", display["p2_count"]),
            ("简历方向", display["resume_count"])]
    parts.append('<p class="conclusion">本报告按当前筛选口径汇总岗位标签需求、共现组合与画像证据分布。</p>')
    parts.append('<h2 id="s0">0. 样本说明</h2><div class="kpis">')
    parts.extend(f'<div class="kpi"><b>{_html(value)}</b><span>{_html(name)}</span></div>' for name, value in kpis)
    meta = [("样本池", _filters(corpus)),
            ("画像映射", f'{display["mapping_source"]}；profile revision {profile_tags.profile_revision}；词表 {profile_tags.taxonomy_version}'),
            ("占比口径", f"标签占比分母为语料使用数 {corpus.jobs_used}；抽取失败条目不计入标签出现次数，但仍保留在语料分母中。"),
            ("抽取失败错误码", "、".join(error_codes) or "无"), ("时间跨度", display["time_span"]),
            ("平台", display["platforms"]), ("筛选条件", _filters(corpus)),
            ("局限", "仅代表已采集样本，不代表全市场；没有投递或面试结果数据。")]
    parts.append('</div><div class="meta-grid">')
    parts.extend(f'<div class="meta-item"><b>{_html(name)}</b>{_html(value)}</div>' for name, value in meta)
    parts.append("</div>")

    parts.append('<h2 id="s1">1. 需求分布</h2>')
    parts.append('<p class="conclusion">标签按出现岗位数排序，must 与 nice 保持原聚合口径。</p>')
    if tags:
        parts.append("<figure>" + _svg_bar_chart(
            [(_tag_display(item.tag, glossary), item.must_count, item.nice_count,
              f"{item.job_count} · {item.share:.1%}") for item in tags],
            aria="标签需求分布：各标签出现岗位数与 must/nice 构成", primary_label="must", secondary_label="nice")
            + f"<figcaption>按出现岗位数排序的前 {len(tags)} 个标签；条形按 must/nice 拆分，右列为岗位数与占比（分母为语料使用数 {corpus.jobs_used}）。</figcaption></figure>")
    parts.append("<details><summary>查看需求分布完整明细</summary>" + _html_table(
        ("标签", "出现岗位数", "占比", "must", "nice"), [
            (_tag_display(item.tag, glossary), item.job_count, f"{item.share:.1%}", item.must_count, item.nice_count)
            for item in tags]) + "</details>")

    parts.append('<h2 id="s2">2. 常见组合</h2>')
    if pair_insights:
        first = pair_insights[0]
        parts.append(f'<p class="conclusion">最常见组合为 <span class="pair-name">{_html(first["pair"])}</span>，'
                     f'同一组合出现在 {first["jobs"]} 个岗位。</p>')
        parts.append('<div class="pair-cards">')
        for item in pair_insights[:3]:
            labels = " + ".join(_glossary_entry(glossary, tag)["label_zh"] for tag in item["tags"])
            chips = "".join(f'<span class="chip">{_tag_html(tag, glossary)}</span>' for tag in item["tags"])
            notes = "".join(
                f'<li>{_tag_html(tag, glossary)}：<span class="tag-hint">{_html(_glossary_entry(glossary, tag)["hint_zh"])}</span></li>'
                for tag in item["tags"] if _glossary_entry(glossary, tag)["hint_zh"])
            parts.append(f'<article class="pair-card"><div class="pair-jobs">{item["jobs"]} 个岗位</div>'
                         f'<div class="pair-name">{_html(item["pair"])}</div>'
                         f'<div class="pair-label">{_html(labels)}</div><p>{chips}</p>'
                         + (f'<ul class="tag-notes">{notes}</ul>' if notes else "")
                         + '<p>这表示同一岗位描述中同时出现了这些技能标签。</p>'
                         + '<p class="muted">准备建议：逐项核对相关技能，整理可验证的项目或工作事实，并说明各项之间的配合方式。</p></article>')
        parts.append("</div>")
        if brief["priority_pair_links"]:
            parts.append('<div class="priority-links"><b>优先补强标签所在的高频组合</b><ul>')
            for link in brief["priority_pair_links"]:
                pair_rows = "、".join(f'{_html(row["pair"])}（{row["jobs"]} 个岗位）' for row in link["pairs"])
                parts.append(f'<li><span class="priority {link["priority"].lower()}">{_html(link["priority"])}</span> '
                             f'{_tag_html(link["tag"], glossary)}：{pair_rows}</li>')
            parts.append("</ul></div>")
        remaining = pair_insights[3:]
        if remaining:
            parts.append('<details><summary>查看其余组合明细</summary>' + _html_table(
                ("组合", "共同出现岗位数"), [(item["pair"], item["jobs"]) for item in remaining]) + "</details>")
    else:
        parts.append('<p class="muted">当前统计没有可展示的共同出现组合。</p>')

    parts.append('<h2 id="s3">3. 时间变化</h2>')
    parts.append('<p class="conclusion">时间桶只统计抽取成功的岗位；失败记录不参与趋势计算。</p>')
    parts.append(f'<p>时间桶只统计抽取成功的岗位；本次有 {_html(failed_jobs)} 条抽取失败记录未参与趋势计算。</p>')
    if trends is not None and trends.status == "ok":
        parts.append(_html_table(("月份", "职位数", *trends.tags), [
            (bucket.bucket, bucket.jobs, *(dict(bucket.tags).get(tag, 0) for tag in trends.tags))
            for bucket in trends.buckets]))
    else:
        reasons = trends.reasons if trends is not None else ("time_statistics_not_available",)
        parts.append('<p class="muted">样本不足；原因：'
                     + _html(display["trend_reason_text"] or "未达到趋势门槛。") + "</p>")

    parts.append('<h2 id="s4">4. 薪资 / 级别 / 领域</h2>')
    parts.append('<p class="conclusion">薪资、级别与领域仅展示程序已有的统计结果。</p>')
    salary = view["salary"]
    if isinstance(salary, Mapping) and salary.get("status") == "ok":
        parts.append(_html_table(("统计项", "可解析样本", "区间"),
                                 [("薪资", salary.get("sample", 0), salary.get("range", ""))]))
    else:
        parts.append("<p>薪资统计未启用；级别与领域仅在程序聚合结果提供且样本达到门槛时展示。</p>")
    for key, title in (("seniority", "级别"), ("domain", "领域")):
        values = view[key]
        if values:
            compact = [(name, count) for name, count in values if count != 1]
            singleton = [(name, count) for name, count in values if count == 1]
            parts.append(_html_table((title, "职位数"), compact))
            if singleton:
                parts.append("<details><summary>查看仅出现 1 次的" + _html(title) + "领域</summary>"
                             + _html_table((title, "职位数"), singleton) + "</details>")
        else:
            parts.append(f'<p class="muted">{_html(title)}：样本不足或未启用。</p>')

    parts.append('<h2 id="s5">5. 你的位置</h2>')
    parts.append('<p class="conclusion">横轴按需求频率分组，纵轴按现有画像证据强度分组。</p>')
    if gaps:
        parts.append("<figure>" + _svg_evidence_matrix(gaps, jobs_used=corpus.jobs_used)
                     + "<figcaption>横轴为需求岗位数，纵轴为画像证据级别；虚线为按样本量计算的“需求高频”门槛。</figcaption></figure>")
    parts.append('<div class="matrix"><div></div><div class="qhead">证据缺失/薄弱</div><div class="qhead">证据已有</div>')
    for demand in ("需求高频", "需求低频"):
        parts.append(f'<div class="qhead">{_html(demand)}</div>')
        for evidence in ("画像缺失/薄弱", "画像已有"):
            members = view["buckets"][(evidence, demand)]
            css = "quad hot" if (evidence, demand) == ("画像缺失/薄弱", "需求高频") else "quad"
            chips = "".join(f'<span class="chip">{_tag_html(tag, glossary)}</span>' for tag in members) or '<span class="muted">—</span>'
            parts.append(f'<div class="{css}"><div>{chips}</div></div>')
    parts.append("</div>")
    parts.append("<details><summary>查看标签证据与需求明细</summary>" + _html_table(
        ("标签", "需求级别", "你的证据", "说明"), [
            (_tag_display(item.tag, glossary), item.demand, item.evidence, f"{item.job_count} 个职位")
            for item in gaps]) + "</details>")

    parts.append('<h2 id="s6">6. 优先补强</h2>')
    parts.append('<p class="conclusion">优先级沿用缺口矩阵的既有判定结果。</p>')
    priority_rows = [(item.priority, _tag_display(item.tag, glossary), item.demand, item.evidence, item.action)
                     for item in gaps if item.priority in {"P0", "P1"}]
    p2_rows = [(item.priority, _tag_display(item.tag, glossary), item.demand, item.evidence, item.action)
               for item in gaps if item.priority == "P2"]
    parts.append(_html_table(("优先级", "标签", "需求", "你的证据", "建议动作"), priority_rows))
    if p2_rows:
        parts.append("<details><summary>查看 P2 事项</summary>" + _html_table(
            ("优先级", "标签", "需求", "你的证据", "建议动作"), p2_rows) + "</details>")
    other_rows = [(item.priority, _tag_display(item.tag, glossary), item.demand, item.evidence, item.action)
                  for item in gaps if item.priority not in {"P0", "P1", "P2"}]
    if other_rows:
        parts.append("<details><summary>查看其他优先级</summary>" + _html_table(
            ("优先级", "标签", "需求", "你的证据", "建议动作"), other_rows) + "</details>")

    parts.append('<h2 id="s7">7. 简历调整方向</h2>')
    if view["resume_rows"]:
        parts.append('<p class="conclusion">以下方向只引用现有强证据事实，需由本人确认其表达方式。</p>')
        rows = []
        for tag, facts in view["resume_items"]:
            fact_text = "、".join(
                f"{topic}（fact_id 已折叠）" if len(fact_id) > 24 else f"{topic or '事实'}（{fact_id}）"
                for topic, fact_id in facts)
            rows.append((_tag_display(tag, glossary), fact_text))
        parts.append(_html_table(("可突出标签", "事实主题"), rows))
        long_ids = [(tag, fact_id) for tag, facts in view["resume_items"] for _, fact_id in facts if len(fact_id) > 24]
        if long_ids:
            parts.append("<details><summary>查看长事实 ID</summary>" + _html_table(("标签", "fact_id"), long_ids) + "</details>")
    else:
        parts.append("<p>没有可基于现有高需求强证据标签生成的简历调整方向。</p>")

    parts.append('<h2 id="s8">8. 局限与下一步</h2>')
    parts.append("<p>本报告只描述当前筛选到的已采集岗位样本；标签质量受词表与抽取覆盖影响。"
                 "可补充更多目标岗位样本，并通过 resume-interview 确认事实后再调整简历。</p>")
    parts.append("</main></body></html>")
    return "\n".join(parts) + "\n"


def build_report_brief(
    corpus: CorpusResult,
    stats: Mapping[str, Any],
    gaps: Sequence[GapItem],
    profile_tags: ProfileTagMap,
    *,
    top_n: int = 15,
    fact_topics: Mapping[str, str] | None = None,
    mapping_source: str = "fresh",
    glossary: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """把渲染所需数据整理为模型可消费的统计摘要；不含 JD、公司或画像正文。"""

    view = _derive(corpus, stats, gaps, profile_tags, top_n=top_n, fact_topics=fact_topics or {})
    trends: TimeBucketResult | None = view["trends"]
    threshold = max(5, math.ceil(0.15 * corpus.jobs_used)) if corpus.jobs_used > 0 else 5
    if trends is not None and trends.status == "ok":
        trend = {"status": "ok", "reasons": [], "buckets": [
            {"bucket": bucket.bucket, "jobs": bucket.jobs, "counts": dict(bucket.tags)}
            for bucket in trends.buckets
        ], "tags": list(trends.tags)}
    else:
        trend = {"status": "insufficient",
                 "reasons": list(trends.reasons if trends is not None else ("time_statistics_not_available",)),
                 "buckets": [], "tags": []}
    tags_brief = [{"tag": item.tag, "jobs": item.job_count, "share": f"{item.share:.1%}",
                   "must": item.must_count, "nice": item.nice_count} for item in view["tags"]]
    pairs_brief = [{"pair": " + ".join(item.tags), "jobs": item.job_count, "tags": list(item.tags)}
                   for item in view["pairs"]]
    gaps_brief = [{"tag": item.tag, "jobs": item.job_count, "demand": item.demand,
                   "evidence": item.evidence, "priority": item.priority, "action": item.action}
                  for item in gaps]
    resume_brief = [{"tag": tag, "facts": [{"topic": topic, "fact_id": fact_id} for topic, fact_id in facts]}
                    for tag, facts in view["resume_items"]]
    tags_in_report = dict.fromkeys(
        [item["tag"] for item in tags_brief]
        + [tag for item in pairs_brief for tag in item["tags"]]
        + [item["tag"] for item in gaps_brief]
    )
    glossary_brief = {tag: _glossary_entry(glossary, tag) for tag in tags_in_report}
    reason_labels = {
        "insufficient_buckets": "可用时间桶不足",
        "insufficient_tag_mentions": "标签在时间桶中的出现次数不足",
        "time_statistics_not_available": "未提供时间统计数据",
    }
    trend_reason_text = "；".join(reason_labels.get(reason, reason) for reason in trend["reasons"])
    if trend["status"] == "ok":
        trend_reason_text = ""
    start = corpus.time_span.get("start")
    end = corpus.time_span.get("end")
    time_span = f"{str(start) if start else '未知'} 至 {str(end) if end else '未知'}"
    platforms = "、".join(f"{name}（{count}）" for name, count in sorted(corpus.platforms.items())) or "未知"
    gap_priority = {item["tag"]: item["priority"] for item in gaps_brief}
    pair_insights = []
    for item in pairs_brief:
        pair_tags = list(dict.fromkeys(item["tags"]))
        pair_insights.append({
            "pair": item["pair"], "jobs": item["jobs"], "tags": pair_tags,
            "labels": [glossary_brief[tag]["label_zh"] for tag in pair_tags],
            "priority_tags": [tag for tag in pair_tags if gap_priority.get(tag) in {"P0", "P1"}],
        })
    priority_pair_links = []
    linked_tags: set[str] = set()
    for gap in gaps_brief:
        tag = gap["tag"]
        if gap["priority"] not in {"P0", "P1"} or tag in linked_tags:
            continue
        linked_pairs = [{"pair": pair["pair"], "jobs": pair["jobs"]}
                        for pair in pair_insights if tag in pair["tags"]]
        if linked_pairs:
            priority_pair_links.append({"tag": tag, "priority": gap["priority"], "pairs": linked_pairs})
            linked_tags.add(tag)
    display = {
        "time_span": time_span, "platforms": platforms,
        "mapping_source": "缓存命中" if mapping_source == "cache" else "本次生成",
        "trend_reason_text": trend_reason_text,
        "tag_count": len(tags_brief), "pair_count": len(pairs_brief),
        "p0_count": sum(item["priority"] == "P0" for item in gaps_brief),
        "p1_count": sum(item["priority"] == "P1" for item in gaps_brief),
        "p2_count": sum(item["priority"] == "P2" for item in gaps_brief),
        "resume_count": len(resume_brief),
    }
    return {
        "meta": {
            "filters": _filters(corpus),
            "mapping_source": "cache" if mapping_source == "cache" else "fresh",
            "profile_revision": profile_tags.profile_revision,
            "taxonomy_version": profile_tags.taxonomy_version,
            "jobs_total": corpus.jobs_total,
            "jobs_used": corpus.jobs_used,
            "share_denominator": corpus.jobs_used,
            "extraction_succeeded": view["succeeded"],
            "extraction_failed": view["failed_jobs"],
            "error_codes": list(view["error_codes"]),
            "empty_text": corpus.jobs_empty_text,
            "duplicates_removed": corpus.duplicates_removed,
            "time_span": {"start": corpus.time_span.get("start"), "end": corpus.time_span.get("end")},
            "platforms": dict(sorted(corpus.platforms.items())),
            "high_demand_threshold": threshold,
        },
        "tags": tags_brief,
        "pairs": [{"pair": item["pair"], "jobs": item["jobs"]} for item in pairs_brief],
        "trend": trend,
        "seniority": [list(item) for item in view["seniority"]],
        "domain": [list(item) for item in view["domain"]],
        "gaps": gaps_brief,
        "resume": resume_brief,
        "glossary": glossary_brief,
        "display": display,
        "pair_insights": pair_insights,
        "priority_pair_links": priority_pair_links,
        "limitations": "本报告只描述当前筛选到的已采集岗位样本；标签质量受词表与抽取覆盖影响。"
                       "仅代表已采集样本，不代表全市场；没有投递或面试结果数据。",
    }


_HTML_SECTIONS = ("0. 样本说明", "1. 需求分布", "2. 常见组合", "3. 时间变化",
                  "4. 薪资 / 级别 / 领域", "5. 你的位置", "6. 优先补强",
                  "7. 简历调整方向", "8. 局限与下一步")
_FORBIDDEN_TAGS = ("script", "iframe", "object", "embed", "link", "form", "base")
_VOID_ELEMENTS = {"area", "base", "br", "col", "embed", "hr", "img", "input",
                  "link", "meta", "param", "source", "track", "wbr"}
_MAX_MODEL_HTML_BYTES = 400 * 1024


class _TagBalance(HTMLParser):
    """检查 HTML 标签是否成对闭合，用于拒绝被截断的模型输出。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.error = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """记录非自闭合开始标签。"""

        if tag not in _VOID_ELEMENTS:
            self.stack.append(tag)

    def handle_endtag(self, tag: str) -> None:
        """按栈匹配结束标签，记录第一次不匹配。"""

        if tag in _VOID_ELEMENTS:
            return
        if not self.stack or self.stack[-1] != tag:
            self.error = True
            if tag in self.stack:
                while self.stack and self.stack.pop() != tag:
                    pass
            return
        self.stack.pop()


def _balanced_html(html: str) -> bool:
    """返回页面标签是否完整闭合。"""

    parser = _TagBalance()
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        return False
    return not parser.error and not parser.stack


def _required_facts(brief: Mapping[str, Any]) -> list[str]:
    """列出模型页面必须原样保留的数字与标签。"""

    meta = brief.get("meta", {})
    facts = [str(meta.get(name, "")) for name in (
        "jobs_total", "jobs_used", "extraction_succeeded", "extraction_failed",
        "empty_text", "duplicates_removed", "high_demand_threshold")]
    facts.extend(item["tag"] for item in brief.get("tags", ()))
    facts.extend(item["pair"] for item in brief.get("pairs", ()))
    for item in brief.get("gaps", ()):
        facts.extend((item["tag"], item["priority"]))
    return [fact for fact in facts if fact]


def verify_model_html(html: object, brief: Mapping[str, Any]) -> str | None:
    """校验模型页面：文档形状、禁用标签、外链、闭合与必需内容；通过返回 None。"""

    if not isinstance(html, str) or not html.strip():
        return "html_empty"
    if len(html.encode("utf-8")) > _MAX_MODEL_HTML_BYTES:
        return "html_too_large"
    lowered = html.lower()
    if not lowered.lstrip().startswith("<!doctype html") or "<html" not in lowered or "<body" not in lowered:
        return "html_not_document"
    if any(f"<{tag}" in lowered for tag in _FORBIDDEN_TAGS):
        return "html_forbidden_tag"
    if re.search(r"<meta[^>]+http-equiv\s*=\s*[\"']?refresh", lowered):
        return "html_forbidden_tag"
    if (re.search(r"(?:src|href)\s*=\s*[\"']?\s*(?:https?:)?//", lowered)
            or "@import" in lowered or re.search(r"url\(\s*[\"']?\s*https?:", lowered)):
        return "html_external_resource"
    if not _balanced_html(html):
        return "html_unbalanced"
    if any(section not in html for section in _HTML_SECTIONS):
        return "html_missing_section"
    for fact in _required_facts(brief):
        if fact not in html and _html(fact) not in html:
            return "html_missing_fact"
    return None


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


__all__ = ["build_report_brief", "render_market_report", "render_market_report_html",
           "render_single_job_report", "verify_model_html"]
