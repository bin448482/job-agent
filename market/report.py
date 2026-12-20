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

_PRIMARY_COLOR = "#0d5c52"
_SECONDARY_COLOR = "#d0ab79"
_EVIDENCE_ROWS = (("strong", "画像强证据", "#0d5c52"),
                  ("partial", "部分证据", "#8f4f10"),
                  ("none", "无证据", "#58625d"))
_SINGLETON_FOLD_THRESHOLD = 4
_SVG_LABEL_MAX_WIDTH = 260
_SVG_LABEL_SCATTER_FONT = 10
_SVG_LABEL_SCATTER_OFFSETS = (0, -13, 13, -26, 26)


def _svg_text_width(text: str, *, font_size: float) -> float:
    """按字符类型估算 SVG 文本宽度：CJK 全宽，ASCII 按 0.6 宽度，用于确定性标签避让。"""

    return sum(font_size * (1.0 if ord(char) > 0x2E7F else 0.6) for char in text)


def _boxes_overlap(first: tuple[float, float, float, float],
                   second: tuple[float, float, float, float], *, pad: float = 1.0) -> bool:
    """判断两个文本框是否重叠（含 1px 间距），用于散点标签布局。"""

    return not (first[2] + pad <= second[0] or second[2] + pad <= first[0]
                or first[3] + pad <= second[1] or second[3] + pad <= first[1])


def _place_scatter_label(
    center_x: float,
    center_y: float,
    text: str,
    placed: list[tuple[float, float, float, float]],
    *,
    plot_left: float,
    plot_right: float,
) -> tuple[float, float, str]:
    """为散点标签选择不与已放置标签重叠的确定性位置，返回 (x, y, text-anchor)。"""

    width = _svg_text_width(text, font_size=_SVG_LABEL_SCATTER_FONT)
    top = _SVG_LABEL_SCATTER_FONT
    for offset in _SVG_LABEL_SCATTER_OFFSETS:
        y = center_y + offset
        for side in ("start", "end"):
            if side == "start":
                x = center_x + 8
                box = (x, y - top, x + width, y + 2)
                if box[2] > plot_right:
                    continue
            else:
                x = center_x - 8
                box = (x - width, y - top, x, y + 2)
                if box[0] < plot_left:
                    continue
            if any(_boxes_overlap(box, other) for other in placed):
                continue
            placed.append(box)
            return x, y, side
    if center_x + 8 + width <= plot_right:
        return center_x + 8, center_y, "start"
    return center_x - 8, center_y, "end"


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
    return (f'<div class="table-wrap"><table class="data-table">'
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>")


def _count_list(rows: Sequence[Sequence[object]]) -> str:
    """把级别或领域计数渲染为响应式紧凑标签卡列表。"""

    items = "".join(
        f'<li class="count-item"><span class="count-name">{_html(name)}</span>'
        f'<span class="count-value">{_html(count)}</span></li>'
        for name, count in rows)
    return f'<ul class="count-grid">{items}</ul>'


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
    for key, title in (("seniority", "级别"), ("domain", "领域")):
        values = view[key]
        if values:
            lines.append("")
            lines.extend(_table((title, "职位数"), values))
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
    max_label_width = max((_svg_text_width(label, font_size=12) for label, *_ in rows), default=0)
    label_width = max(label_width, min(math.ceil(max_label_width) + 16, _SVG_LABEL_MAX_WIDTH))
    plot_left = label_width + 8
    plot_width = width - plot_left - value_width - 8
    height = top + row_height * max(1, len(rows)) + bottom
    max_total = max((primary + secondary for _, primary, secondary, _ in rows), default=0) or 1

    def scale(value: float) -> float:
        return plot_left + plot_width * value / max_total

    parts = [f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" aria-label="{_html(aria)}">']
    parts.append(f'<rect x="{plot_left}" y="8" width="10" height="10" fill="{_PRIMARY_COLOR}" />')
    parts.append(f'<text x="{plot_left + 16}" y="17" font-size="11" fill="#58625d">{_html(primary_label)}</text>')
    if secondary_label:
        parts.append(f'<rect x="{plot_left + 76}" y="8" width="10" height="10" fill="{_SECONDARY_COLOR}" />')
        parts.append(f'<text x="{plot_left + 92}" y="17" font-size="11" fill="#58625d">{_html(secondary_label)}</text>')
    for index in range(5):
        value = max_total * index / 4
        position = scale(value)
        parts.append(f'<line x1="{position:.1f}" y1="{top - 6}" x2="{position:.1f}" y2="{height - bottom + 4}" stroke="#e7dfd0" stroke-width="1" />')
        parts.append(f'<text x="{position:.1f}" y="{height - 8}" font-size="10" text-anchor="middle" fill="#8a8377">{value:.0f}</text>')
    for index, (label, primary, secondary, note) in enumerate(rows):
        center = top + row_height * index + row_height / 2
        bar_top = center - 8
        parts.append(f'<text x="{label_width - 8}" y="{center + 4:.1f}" font-size="12" text-anchor="end" fill="#434c47">{_html(label)}</text>')
        if primary > 0:
            parts.append(f'<rect x="{plot_left:.1f}" y="{bar_top:.1f}" width="{max(1.0, scale(primary) - plot_left):.1f}" height="16" fill="{_PRIMARY_COLOR}" rx="2" />')
        if secondary > 0:
            start = scale(primary)
            parts.append(f'<rect x="{start:.1f}" y="{bar_top:.1f}" width="{max(1.0, scale(primary + secondary) - start):.1f}" height="16" fill="{_SECONDARY_COLOR}" rx="2" />')
        parts.append(f'<text x="{width - 8}" y="{center + 4:.1f}" font-size="11" text-anchor="end" fill="#58625d">{_html(note)}</text>')
    parts.append("</svg>")
    return "".join(parts)


def _svg_evidence_matrix(gaps: Sequence[GapItem], *, jobs_used: int, width: int = 780) -> str:
    """按需求岗位数与画像证据级别绘制内联 SVG 散点矩阵，并标注高频门槛。"""

    row_height = 64
    top = 30
    left = 132
    max_tag_width = max((_svg_text_width(item.tag, font_size=_SVG_LABEL_SCATTER_FONT)
                         for item in gaps), default=0)
    right = max(44, min(math.ceil(max_tag_width) + 20, 180))
    label_right = width - 8
    height = top + row_height * len(_EVIDENCE_ROWS) + 30
    max_count = max((item.job_count for item in gaps), default=0) or 1
    threshold = max(5, math.ceil(0.15 * jobs_used)) if jobs_used > 0 else 5

    def scale(value: int) -> float:
        return left + (width - left - right) * min(value, max_count) / max_count

    parts = [f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" aria-label="需求岗位数与画像证据级别矩阵">']
    for index, (level, label, color) in enumerate(_EVIDENCE_ROWS):
        center = top + row_height * index + row_height / 2
        parts.append(f'<line x1="{left}" y1="{center + row_height / 2:.1f}" x2="{width - right}" y2="{center + row_height / 2:.1f}" stroke="#e7dfd0" stroke-width="1" />')
        parts.append(f'<text x="{left - 10}" y="{center + 4:.1f}" font-size="12" text-anchor="end" fill="{color}">{_html(label)}</text>')
        row_items = sorted((item for item in gaps if item.evidence == level), key=lambda item: -item.job_count)
        placed: list[tuple[float, float, float, float]] = []
        for position, item in enumerate(row_items):
            center_x = scale(item.job_count)
            center_y = center + (0, -15, 15, -28, 28)[position % 5]
            parts.append(f'<circle cx="{center_x:.1f}" cy="{center_y:.1f}" r="4" fill="{color}" />')
            text_x, text_y, anchor = _place_scatter_label(
                center_x, center, item.tag, placed,
                plot_left=left, plot_right=label_right)
            parts.append(f'<text x="{text_x:.1f}" y="{text_y + 4:.1f}" font-size="10" '
                         f'text-anchor="{anchor}" fill="#58625d">{_html(item.tag)}</text>')
    position = scale(threshold)
    parts.append(f'<line x1="{position:.1f}" y1="{top - 6}" x2="{position:.1f}" y2="{height - 26:.1f}" stroke="#8a8377" stroke-width="1" stroke-dasharray="4 3" />')
    parts.append(f'<text x="{position + 4:.1f}" y="{top - 12}" font-size="10" fill="#58625d">高频门槛 {threshold}</text>')
    for value in sorted({0, max_count // 2, max_count}):
        parts.append(f'<text x="{scale(value):.1f}" y="{height - 8}" font-size="10" text-anchor="middle" fill="#8a8377">{value}</text>')
    parts.append("</svg>")
    return "".join(parts)


def _html_style() -> str:
    """返回报告内联样式，保证单文件离线可读并呈现暖米色编辑部视觉。"""

    return """
    :root{color-scheme:light;--paper:#f6f3ec;--paper-raised:#fffdf8;--ink:#1b2320;
          --ink-soft:#434c47;--muted:#58625d;--hairline:rgba(27,35,32,.14);
          --hairline-strong:rgba(27,35,32,.28);--accent:#0d5c52;--accent-soft:#d9ebe6;
          --amber:#8f4f10;--amber-soft:#f3e4cf;--rust:#8a3a25;--p0:#8a3a25;--p1:#8f4f10;
          --p2:#58625d;--serif:Georgia,"Source Han Serif SC","Songti SC","SimSun",serif;
          --sans:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",
          "Noto Sans CJK SC",sans-serif;--radius:4px}
    *{box-sizing:border-box}
    html{scroll-behavior:smooth;-webkit-text-size-adjust:100%}
    body{margin:0;background:var(--paper);color:var(--ink);font-family:var(--sans);
         font-size:16px;line-height:1.7;overflow-x:clip}
    img,svg{max-width:100%}svg{display:block}
    a{color:var(--accent);text-underline-offset:3px}
    a:hover{color:var(--ink)}
    :focus-visible{outline:2px solid var(--accent);outline-offset:3px;border-radius:2px}
    .skip-link{position:absolute;left:16px;top:-60px;z-index:20;padding:8px 14px;
               background:var(--ink);color:#fff;text-decoration:none;border-radius:var(--radius)}
    .skip-link:focus{top:12px}
    .site-header{position:sticky;top:0;z-index:10;background:rgba(246,243,236,.94);
                 border-bottom:1px solid var(--hairline);backdrop-filter:blur(8px)}
    .header-inner{max-width:1180px;margin:0 auto;padding:12px clamp(20px,5vw,48px);
                  display:flex;align-items:center;justify-content:space-between;gap:20px}
    .brand{display:flex;align-items:baseline;gap:10px;font-family:var(--serif);font-size:17px;
           letter-spacing:.02em;white-space:nowrap}
    .brand-mark{display:inline-block;width:10px;height:10px;background:var(--accent);
                border-radius:50%;align-self:center}
    .brand small{font-family:var(--sans);font-size:11px;color:var(--muted);
                 letter-spacing:.12em;text-transform:uppercase}
    .site-nav{display:flex;flex-wrap:wrap;gap:4px 16px;justify-content:flex-end}
    .site-nav a{color:var(--ink-soft);text-decoration:none;font-size:13px;padding:4px 2px;
                border-bottom:2px solid transparent}
    .site-nav a:hover{color:var(--accent);border-bottom-color:var(--accent)}
    main{display:block}
    .wrap{max-width:1180px;margin:0 auto;padding-left:clamp(20px,5vw,48px);
          padding-right:clamp(20px,5vw,48px)}
    .cover{padding:clamp(56px,9vw,104px) 0 clamp(48px,7vw,80px);
           border-bottom:1px solid var(--hairline-strong)}
    .cover-grid{display:grid;grid-template-columns:minmax(0,1.55fr) minmax(260px,.85fr);
                gap:clamp(32px,5vw,72px);align-items:end}
    .eyebrow{margin:0 0 18px;font-size:12px;letter-spacing:.16em;color:var(--accent);font-weight:600}
    .cover h1{margin:0;font-family:var(--serif);font-weight:600;font-size:clamp(34px,5.6vw,68px);
              line-height:1.1;letter-spacing:-.015em;text-wrap:balance}
    .cover h1 .title-line{display:block}
    .cover h1 .subtitle{display:block;margin-top:12px;font-family:var(--sans);
                   font-size:clamp(16px,1.9vw,22px);font-weight:400;line-height:1.5;
                   color:var(--ink-soft);letter-spacing:0}
    .deck{margin:26px 0 0;max-width:60ch;font-size:16px;color:var(--ink-soft)}
    .cover-meta{display:flex;flex-wrap:wrap;gap:8px 28px;margin:32px 0 0;padding:18px 0 0;
                border-top:1px solid var(--hairline);font-size:13px;color:var(--muted);list-style:none}
    .cover-meta strong{display:block;font-size:11px;letter-spacing:.1em;color:var(--muted);font-weight:600}
    .cover-plate{position:relative;padding:24px;background:var(--paper-raised);
                 border:1px solid var(--hairline-strong);border-top:4px solid var(--ink);
                 box-shadow:8px 8px 0 rgba(27,35,32,.06)}
    .cover-plate::after{content:"";position:absolute;inset:12px;border:1px solid var(--hairline);
                        pointer-events:none}
    .plate-kicker{margin:0 0 20px;font-size:11px;letter-spacing:.16em;color:var(--muted)}
    .plate-number{margin:0;font-family:var(--serif);font-size:clamp(44px,5vw,64px);line-height:1}
    .plate-number small{font-family:var(--sans);font-size:13px;letter-spacing:.04em;color:var(--muted);
                        display:block;margin-bottom:10px}
    .plate-note{margin:18px 0 0;padding-top:16px;border-top:1px solid var(--hairline);
                font-size:13px;line-height:1.65;color:var(--ink-soft)}
    .plate-bars{display:grid;grid-template-columns:repeat(6,1fr);gap:6px;align-items:end;
                height:84px;margin-top:22px}
    .plate-bars span{display:block;background:var(--accent)}
    section.block{padding:clamp(48px,7vw,84px) 0;border-bottom:1px solid var(--hairline);
                  scroll-margin-top:72px}
    .section-head{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.1fr);
                  gap:12px 56px;align-items:end;margin-bottom:clamp(26px,4vw,42px)}
    .section-index{margin:0 0 8px;font-size:11px;letter-spacing:.16em;color:var(--accent);font-weight:600}
    .section-head h2{margin:0;font-family:var(--serif);font-size:clamp(26px,3.4vw,40px);
                     line-height:1.2;font-weight:600;letter-spacing:-.01em}
    .section-head .lede{margin:0;color:var(--ink-soft);font-size:15px;line-height:1.7}
    .summary-lead{margin:0 0 18px;font-family:var(--serif);font-size:clamp(19px,2.1vw,25px);line-height:1.55}
    .summary-lead strong{color:var(--accent);font-weight:600}
    .kicker-note{margin:0;font-size:12px;color:var(--muted)}
    .kpi-grid{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:16px;margin:0 0 20px}
    .kpi-card{padding:18px 18px 14px;background:var(--paper-raised);border:1px solid var(--hairline);
              border-top:1px solid var(--hairline-strong);min-width:0}
    .kpi-label{margin:0;font-size:12px;letter-spacing:.06em;color:var(--muted)}
    .kpi-value{margin:10px 0 0;font-family:var(--serif);font-size:clamp(24px,2.4vw,32px);
               line-height:1.1;word-break:break-word;font-variant-numeric:tabular-nums}
    .panel{background:var(--paper-raised);border:1px solid var(--hairline);
           padding:clamp(20px,2.8vw,30px);min-width:0}
    .panel + .panel{margin-top:20px}
    .two-col{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(0,.85fr);
             gap:clamp(24px,3.4vw,44px);align-items:start}
    .panel-title{margin:0 0 4px;font-size:15px;font-weight:600}
    .panel-sub{margin:0 0 22px;font-size:12px;color:var(--muted)}
    .count-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:8px;
                margin:12px 0 0;padding:0;list-style:none}
    .count-item{display:flex;align-items:baseline;justify-content:space-between;gap:10px;
                padding:8px 12px;border:1px solid var(--hairline);background:var(--paper);
                font-size:13px;line-height:1.45;color:var(--ink-soft);min-width:0}
    .count-name{overflow-wrap:anywhere;min-width:0}
    .count-value{flex:0 0 auto;white-space:nowrap;font-family:var(--serif);font-size:16px;
                 color:var(--accent);font-variant-numeric:tabular-nums}
    figure{margin:0}
    figcaption{color:var(--muted);font-size:12px;margin-top:10px}
    .meta-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
    .meta-item{border:1px solid var(--hairline);background:var(--paper-raised);
               padding:12px 14px;overflow-wrap:anywhere;font-size:13px;color:var(--ink-soft)}
    .meta-item b{display:block;font-size:11px;letter-spacing:.08em;color:var(--muted);
                 margin-bottom:4px;font-weight:600}
    .table-wrap{overflow-x:auto;margin:10px 0 4px}
    .data-table{width:100%;border-collapse:collapse;font-size:13px}
    .data-table th,.data-table td{padding:10px 12px;text-align:left;vertical-align:top;
                                  border-bottom:1px solid var(--hairline);overflow-wrap:anywhere}
    .data-table th{font-size:11px;letter-spacing:.06em;text-transform:uppercase;
                   color:var(--muted);font-weight:600;border-bottom:1px solid var(--hairline-strong)}
    .data-table tbody tr:last-child td{border-bottom:0}
    details{margin:16px 0 0;border-top:1px solid var(--hairline);padding-top:12px}
    details summary{cursor:pointer;color:var(--accent);font-weight:600;font-size:13px}
    details[open] summary{margin-bottom:8px}
    .notice{margin:0;padding:12px 14px;border-left:3px solid var(--amber);background:var(--amber-soft);
            color:var(--amber);font-size:13px}
    .muted{color:var(--muted)}
    .insight-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;margin:18px 0}
    .insight-card{padding:16px 18px;border:1px solid var(--hairline);border-left:3px solid var(--accent);
                  background:var(--paper-raised);font-size:13px;color:var(--ink-soft);min-width:0}
    .insight-card h3{margin:0 0 6px;font-family:var(--serif);font-size:18px;color:var(--ink);
                     overflow-wrap:anywhere}
    .pair-jobs{margin:0 0 4px;font-family:var(--serif);font-size:22px;color:var(--accent);
               font-variant-numeric:tabular-nums}
    .pair-name{font-weight:600;overflow-wrap:anywhere}
    .pair-label{color:var(--muted);font-size:12px}
    .insight-card p{margin:8px 0}
    .chip{display:inline-block;max-width:100%;margin:2px 4px 2px 0;padding:2px 8px;
          background:var(--accent-soft);color:var(--ink);font-size:12px;border-radius:var(--radius);
          overflow-wrap:anywhere}
    .tag-en{font-weight:600;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12px}
    .tag-hint{color:var(--muted);font-size:11px}
    .tag-notes{font-size:12px;margin:8px 0;padding-left:18px}
    .priority-links{border-left:3px solid var(--accent);padding:12px 14px;background:var(--paper-raised);
                    border-top:1px solid var(--hairline);border-right:1px solid var(--hairline);
                    border-bottom:1px solid var(--hairline);margin:18px 0}
    .priority-links ul{margin:8px 0 0;overflow-wrap:anywhere}
    .priority{font-weight:700}
    .priority.p0{color:var(--p0)}
    .priority.p1{color:var(--p1)}
    .priority.p2{color:var(--p2)}
    .matrix{display:grid;grid-template-columns:132px minmax(0,1fr) minmax(0,1fr);
            grid-template-rows:auto minmax(96px,1fr) minmax(96px,1fr);gap:8px;margin:14px 0}
    .qhead{color:var(--muted);font-size:12px;display:flex;align-items:center;padding:4px}
    .quad{border:1px solid var(--hairline);padding:12px;font-size:12px;min-height:96px;
          background:var(--paper-raised);min-width:0}
    .quad.hot{background:#fef3f2;border-color:#f5c2bd}
    .quad.hot .chip{background:#fffdf8;border:1px solid #f5c2bd}
    .actions-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:16px;margin:16px 0}
    .action-card{background:var(--paper-raised);border:1px solid var(--hairline);padding:18px 20px;
                 display:flex;flex-direction:column;min-width:0}
    .action-card.p0{border-left:3px solid var(--p0)}
    .action-card.p1{border-left:3px solid var(--p1)}
    .action-head{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:12px}
    .action-step{display:inline-flex;width:28px;height:28px;align-items:center;justify-content:center;
                 font-family:var(--serif);font-size:13px;color:var(--paper);background:var(--accent);
                 border-radius:50%}
    .action-card h3{margin:0 0 8px;font-size:16px;font-weight:600;overflow-wrap:anywhere}
    .action-meta{margin:0 0 8px;font-size:12px;color:var(--muted)}
    .action-card p{margin:0 0 8px;font-size:13px;color:var(--ink-soft)}
    .resume-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:16px;margin:16px 0}
    .resume-card{background:var(--paper-raised);border:1px solid var(--hairline);
                 border-top:1px solid var(--hairline-strong);padding:18px;min-width:0}
    .resume-card h3{margin:0 0 10px;font-size:15px;font-weight:600;overflow-wrap:anywhere}
    .fact-list{margin:0;padding-left:18px;font-size:13px;color:var(--ink-soft)}
    .fact-list li{margin:4px 0;overflow-wrap:anywhere}
    footer.report-footer{background:var(--ink);color:#dfe5e1;padding:clamp(40px,6vw,64px) 0;
                         font-size:13px;line-height:1.75}
    .footer-grid{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.3fr);
                 gap:32px 56px}
    footer.report-footer h2{margin:0 0 10px;font-family:var(--serif);color:#fff;font-size:20px;font-weight:600}
    footer.report-footer h3{margin:0 0 8px;font-size:12px;letter-spacing:.1em;color:#a9b7b0}
    footer.report-footer p{margin:0 0 10px;color:#c5d0ca}
    footer.report-footer ul{margin:0;padding-left:18px;color:#c5d0ca}
    footer.report-footer .section-index{color:#a9b7b0}
    .footer-disclaimer{margin-top:20px;padding-top:16px;border-top:1px solid rgba(255,255,255,.16);
                       font-size:12px;color:#9fada6}
    @media (max-width:980px){
      .cover-grid,.two-col,.footer-grid{grid-template-columns:minmax(0,1fr)}
      .section-head{grid-template-columns:minmax(0,1fr)}
      .cover-plate{max-width:520px}
      .kpi-grid{grid-template-columns:repeat(3,minmax(0,1fr))}
      .insight-grid{grid-template-columns:repeat(2,minmax(0,1fr))}
    }
    @media (max-width:720px){
      .header-inner{flex-direction:column;align-items:flex-start;gap:8px}
      .site-nav{justify-content:flex-start;gap:2px 12px}
      .site-nav a{font-size:12px}
    }
    @media (max-width:640px){
      .insight-grid{grid-template-columns:minmax(0,1fr)}
      .meta-grid{grid-template-columns:minmax(0,1fr)}
      .kpi-grid{grid-template-columns:repeat(2,minmax(0,1fr))}
      .matrix{grid-template-columns:92px minmax(0,1fr) minmax(0,1fr);gap:5px}
      .quad{padding:8px;min-height:80px}
    }
    @media (max-width:480px){
      .cover h1{font-size:30px}
      .kpi-card{padding:13px}
      .action-step{width:26px;height:26px;font-size:12px}
    }
    @media print{
      :root{--paper:#fff;--paper-raised:#fff}
      html{scroll-behavior:auto}
      body{font-size:11pt}
      .site-header,.skip-link{display:none!important}
      .cover{padding-top:0}
      section.block{break-inside:avoid-page;padding:24px 0}
      .cover-plate,.panel,.kpi-card,.action-card,.insight-card,.resume-card,.meta-item{
        break-inside:avoid;box-shadow:none}
      .table-wrap{overflow:visible}
      footer.report-footer{background:#fff;color:#1b2320;border-top:1px solid #1b2320}
      footer.report-footer h2,footer.report-footer h3,footer.report-footer .section-index{color:#1b2320}
      footer.report-footer p,footer.report-footer ul,.footer-disclaimer{color:#1b2320}
    }
    """


def _html_section_head(index_label: str, sid: str, title: str, lede: str = "") -> str:
    """渲染统一章节头：小字序号、衬线标题与可选的结论句。"""

    lede_html = f'<p class="lede">{_html(lede)}</p>' if lede else ""
    return (f'<div class="section-head"><div><p class="section-index">{_html(index_label)}</p>'
            f'<h2 id="{_html(sid)}">{_html(title)}</h2></div>{lede_html}</div>')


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
    """把同源市场统计渲染为带固定编辑部视觉系统的单文件 HTML。"""

    view = _derive(corpus, stats, gaps, profile_tags, top_n=top_n, fact_topics=fact_topics or {})
    tags: Sequence[TagDemand] = view["tags"]
    trends: TimeBucketResult | None = view["trends"]
    failed_jobs = view["failed_jobs"]
    error_codes = view["error_codes"]
    brief = build_report_brief(corpus, stats, gaps, profile_tags, top_n=top_n,
                               fact_topics=fact_topics, mapping_source=mapping_source, glossary=glossary)
    display = brief["display"]
    pair_insights = brief["pair_insights"]

    nav_items = (
        ("s0", "样本说明"), ("s1", "需求分布"), ("s2", "常见组合"), ("s3", "时间变化"),
        ("s4", "薪资 / 级别 / 领域"), ("s5", "你的位置"), ("s6", "优先补强"),
        ("s7", "简历调整方向"), ("s8", "局限与下一步"),
    )
    parts: list[str] = [
        "<!DOCTYPE html>",
        '<html lang="zh-CN">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        "<title>样本池岗位需求与个人差距报告</title>",
        f"<style>{_html_style()}</style>",
        "</head>",
        "<body>",
        '<a class="skip-link" href="#main-content">跳到报告正文</a>',
        '<header class="site-header"><div class="header-inner">',
        '<div class="brand"><span class="brand-mark" aria-hidden="true"></span>'
        '<span>岗位需求报告</span><small>JOB SUPERVISOR</small></div>',
        '<nav class="site-nav" aria-label="报告章节">',
    ]
    parts.extend(f'<a href="#{sid}">{_html(label)}</a>' for sid, label in nav_items)
    parts.append("</nav></div></header>")
    parts.append('<main id="main-content">')

    parts.append('<section class="cover" aria-labelledby="report-title"><div class="wrap cover-grid"><div>')
    parts.append('<p class="eyebrow">JOB SUPERVISOR · MARKET REPORT</p>')
    parts.append('<h1 id="report-title">'
                 '<span class="title-line">样本池岗位需求与</span>'
                 '<span class="title-line">个人差距报告</span>'
                 '<span class="subtitle">岗位标签需求、共现组合与画像证据分布</span></h1>')
    parts.append(f'<p class="deck">覆盖 {_html(display["tag_count"])} 个标签、'
                 f'{_html(display["pair_count"])} 组共同出现组合；语料使用 {_html(brief["meta"]["jobs_used"])} 个岗位。</p>')
    parts.append('<ul class="cover-meta">')
    cover_meta = (
        ("语料使用", brief["meta"]["jobs_used"]),
        ("抽取成功 / 失败", f'{brief["meta"]["extraction_succeeded"]} / {brief["meta"]["extraction_failed"]}'),
        ("时间跨度", display["time_span"]),
        ("画像映射", display["mapping_source"]),
    )
    for name, value in cover_meta:
        parts.append(f'<li><strong>{_html(name)}</strong>{_html(value)}</li>')
    parts.append("</ul></div>")

    parts.append('<aside class="cover-plate" aria-label="报告摘要数据">')
    parts.append('<p class="plate-kicker">REPORT OVERVIEW</p>')
    parts.append(f'<p class="plate-number"><small>语料使用岗位数</small>{_html(brief["meta"]["jobs_used"])}</p>')
    if tags:
        max_jobs = max(item.job_count for item in tags) or 1
        bars = []
        for item in tags[:6]:
            pct = max(4, min(100, round(item.job_count / max_jobs * 100)))
            opacity = round(0.35 + 0.65 * pct / 100, 2)
            bars.append(f'<span style="height:{pct}%;opacity:{opacity}" '
                        f'title="{_html(_tag_display(item.tag, glossary))}"></span>')
        parts.append('<div class="plate-bars" aria-hidden="true">' + "".join(bars) + "</div>")
        top = tags[0]
        parts.append(f'<p class="plate-note">出现最多的标签：{_html(_tag_display(top.tag, glossary))}'
                     f'（{_html(top.job_count)} 个岗位，占比 {_html(f"{top.share:.1%}")}）。</p>')
    else:
        parts.append('<p class="plate-note">当前筛选没有可展示的标签统计。</p>')
    parts.append("</aside></div></section>")

    parts.append('<section class="block" aria-labelledby="s0"><div class="wrap">')
    parts.append(_html_section_head("00 / SAMPLE", "s0", "0. 样本说明",
                                    "按当前筛选口径披露样本、抽取与占比口径。"))
    parts.append('<p class="summary-lead">本报告按当前筛选口径汇总岗位标签需求、共现组合与画像证据分布。</p>')
    kpis = [("采集", corpus.jobs_total), ("语料使用", corpus.jobs_used), ("抽取成功", view["succeeded"]),
            ("抽取失败", failed_jobs), ("空文本", corpus.jobs_empty_text), ("去重", corpus.duplicates_removed),
            ("P0", display["p0_count"]), ("P1", display["p1_count"]), ("P2", display["p2_count"]),
            ("简历方向", display["resume_count"])]
    parts.append('<div class="kpi-grid">')
    parts.extend(f'<article class="kpi-card"><p class="kpi-label">{_html(name)}</p>'
                 f'<p class="kpi-value">{_html(value)}</p></article>' for name, value in kpis)
    parts.append('</div>')
    meta = [("样本池", _filters(corpus)),
            ("画像映射", f'{display["mapping_source"]}；profile revision {profile_tags.profile_revision}；词表 {profile_tags.taxonomy_version}'),
            ("占比口径", f"标签占比分母为语料使用数 {corpus.jobs_used}；抽取失败条目不计入标签出现次数，但仍保留在语料分母中。"),
            ("抽取失败错误码", "、".join(error_codes) or "无"), ("时间跨度", display["time_span"]),
            ("平台", display["platforms"]), ("筛选条件", _filters(corpus)),
            ("局限", "仅代表已采集样本，不代表全市场；没有投递或面试结果数据。")]
    parts.append('<div class="meta-grid">')
    parts.extend(f'<div class="meta-item"><b>{_html(name)}</b>{_html(value)}</div>' for name, value in meta)
    parts.append("</div></div></section>")

    parts.append('<section class="block" aria-labelledby="s1"><div class="wrap">')
    parts.append(_html_section_head("01 / DEMAND", "s1", "1. 需求分布",
                                    "标签按出现岗位数排序，must 与 nice 保持原聚合口径。"))
    parts.append('<div class="panel"><h3 class="panel-title">标签需求分布</h3>'
                 f'<p class="panel-sub">按出现岗位数排序的前 {_html(len(tags))} 个标签；'
                 f'条形按 must/nice 拆分，右列为岗位数与占比（分母为语料使用数 {_html(corpus.jobs_used)}）。</p>')
    if tags:
        parts.append("<figure>" + _svg_bar_chart(
            [(_tag_display(item.tag, glossary), item.must_count, item.nice_count,
              f"{item.job_count} · {item.share:.1%}") for item in tags],
            aria="标签需求分布：各标签出现岗位数与 must/nice 构成", primary_label="must", secondary_label="nice")
            + f"<figcaption>按出现岗位数排序的前 {len(tags)} 个标签；条形按 must/nice 拆分，"
              f"右列为岗位数与占比（分母为语料使用数 {corpus.jobs_used}）。</figcaption></figure>")
    parts.append("<details><summary>查看需求分布完整明细</summary>" + _html_table(
        ("标签", "出现岗位数", "占比", "must", "nice"), [
            (_tag_display(item.tag, glossary), item.job_count, f"{item.share:.1%}", item.must_count, item.nice_count)
            for item in tags]) + "</details>")
    parts.append("</div></div></section>")

    parts.append('<section class="block" aria-labelledby="s2"><div class="wrap">')
    if pair_insights:
        first = pair_insights[0]
        parts.append(_html_section_head(
            "02 / CO-OCCURRENCE", "s2", "2. 常见组合",
            f'最常见组合为 {first["pair"]}，同一组合出现在 {first["jobs"]} 个岗位。'))
        parts.append('<div class="insight-grid">')
        for item in pair_insights[:3]:
            labels = " + ".join(_glossary_entry(glossary, tag)["label_zh"] for tag in item["tags"])
            chips = "".join(f'<span class="chip">{_tag_html(tag, glossary)}</span>' for tag in item["tags"])
            notes = "".join(
                f'<li>{_tag_html(tag, glossary)}：<span class="tag-hint">{_html(_glossary_entry(glossary, tag)["hint_zh"])}</span></li>'
                for tag in item["tags"] if _glossary_entry(glossary, tag)["hint_zh"])
            parts.append(f'<article class="insight-card"><p class="pair-jobs">{_html(item["jobs"])} 个岗位</p>'
                         f'<h3 class="pair-name">{_html(item["pair"])}</h3>'
                         f'<p class="pair-label">{_html(labels)}</p><p>{chips}</p>'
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
        parts.append(_html_section_head("02 / CO-OCCURRENCE", "s2", "2. 常见组合"))
        parts.append('<p class="muted">当前统计没有可展示的共同出现组合。</p>')
    parts.append("</div></section>")

    parts.append('<section class="block" aria-labelledby="s3"><div class="wrap">')
    parts.append(_html_section_head("03 / TREND", "s3", "3. 时间变化",
                                    "时间桶只统计抽取成功的岗位；失败记录不参与趋势计算。"))
    parts.append('<div class="panel"><p class="kicker-note">'
                 f'时间桶只统计抽取成功的岗位；本次有 {_html(failed_jobs)} 条抽取失败记录未参与趋势计算。</p>')
    if trends is not None and trends.status == "ok":
        parts.append(_html_table(("月份", "职位数", *trends.tags), [
            (bucket.bucket, bucket.jobs, *(dict(bucket.tags).get(tag, 0) for tag in trends.tags))
            for bucket in trends.buckets]))
    else:
        parts.append('<p class="notice">样本不足；原因：'
                     + _html(display["trend_reason_text"] or "未达到趋势门槛。") + "</p>")
    parts.append("</div></div></section>")

    parts.append('<section class="block" aria-labelledby="s4"><div class="wrap">')
    salary = view["salary"]
    salary_ok = isinstance(salary, Mapping) and salary.get("status") == "ok"
    seniority_values = view["seniority"]
    domain_values = view["domain"]
    lede_parts = []
    if salary_ok:
        lede_parts.append("薪资")
    if seniority_values:
        lede_parts.append("级别")
    if domain_values:
        lede_parts.append("领域")
    s4_lede = ("、".join(lede_parts) + "仅展示程序已有的统计结果。") if lede_parts else ""
    parts.append(_html_section_head("04 / COMPENSATION", "s4", "4. 薪资 / 级别 / 领域", s4_lede))
    if salary_ok:
        parts.append('<div class="panel"><h3 class="panel-title">薪资</h3>'
                     '<p class="panel-sub">可解析样本与区间</p>'
                     + _html_table(("统计项", "可解析样本", "区间"),
                                   [("薪资", salary.get("sample", 0), salary.get("range", ""))])
                     + "</div>")
    for values, title in ((seniority_values, "级别"), (domain_values, "领域")):
        if not values:
            continue
        compact = [(name, count) for name, count in values if count > 1]
        singleton = [(name, count) for name, count in values if count == 1]
        fold_singletons = bool(compact) and len(singleton) >= _SINGLETON_FOLD_THRESHOLD
        parts.append(f'<div class="panel"><h3 class="panel-title">{_html(title)}</h3>')
        if fold_singletons:
            parts.append(_count_list(compact))
            parts.append(f'<details><summary>查看仅出现 1 次的{_html(title)}</summary>'
                         + _count_list(singleton) + "</details>")
        else:
            parts.append(_count_list(values))
        parts.append("</div>")
    parts.append("</div></section>")

    parts.append('<section class="block" aria-labelledby="s5"><div class="wrap">')
    parts.append(_html_section_head("05 / POSITION", "s5", "5. 你的位置",
                                    "横轴按需求频率分组，纵轴按现有画像证据强度分组。"))
    parts.append('<div class="panel">')
    if gaps:
        parts.append("<figure>" + _svg_evidence_matrix(gaps, jobs_used=corpus.jobs_used)
                     + "<figcaption>横轴为需求岗位数，纵轴为画像证据级别；"
                       "虚线为按样本量计算的“需求高频”门槛。</figcaption></figure>")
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
    parts.append("</div></div></section>")

    parts.append('<section class="block" aria-labelledby="s6"><div class="wrap">')
    parts.append(_html_section_head("06 / PRIORITIES", "s6", "6. 优先补强",
                                    "优先级沿用缺口矩阵的既有判定结果。"))
    priority_items = [item for item in gaps if item.priority in {"P0", "P1"}]
    p2_items = [item for item in gaps if item.priority == "P2"]
    other_items = [item for item in gaps if item.priority not in {"P0", "P1", "P2"}]
    if priority_items:
        parts.append('<div class="actions-grid">')
        for index, item in enumerate(priority_items, start=1):
            parts.append(
                f'<article class="action-card {_html(item.priority.lower())}">'
                f'<div class="action-head"><span class="action-step" aria-hidden="true">{index:02d}</span>'
                f'<span class="priority {_html(item.priority.lower())}">{_html(item.priority)}</span></div>'
                f'<h3>{_tag_html(item.tag, glossary)}</h3>'
                f'<p class="action-meta">需求 {_html(item.demand)} · 你的证据 {_html(item.evidence)} · '
                f'{_html(item.job_count)} 个职位</p>'
                f'<p>{_html(item.action)}</p></article>')
        parts.append("</div>")
    if p2_items:
        parts.append('<details><summary>查看 P2 事项</summary>' + _html_table(
            ("优先级", "标签", "需求", "你的证据", "建议动作"), [
                (item.priority, _tag_display(item.tag, glossary), item.demand, item.evidence, item.action)
                for item in p2_items]) + "</details>")
    if other_items:
        parts.append('<details><summary>查看其他优先级</summary>' + _html_table(
            ("优先级", "标签", "需求", "你的证据", "建议动作"), [
                (item.priority, _tag_display(item.tag, glossary), item.demand, item.evidence, item.action)
                for item in other_items]) + "</details>")
    if not priority_items and not p2_items and not other_items:
        parts.append('<p class="muted">当前没有需要列出的优先补强事项。</p>')
    parts.append("</div></section>")

    parts.append('<section class="block" aria-labelledby="s7"><div class="wrap">')
    resume_lede = "以下方向只引用现有强证据事实，需由本人确认其表达方式。" if view["resume_rows"] else ""
    parts.append(_html_section_head("07 / RESUME", "s7", "7. 简历调整方向", resume_lede))
    if view["resume_rows"]:
        parts.append('<div class="resume-grid">')
        for tag, facts in view["resume_items"]:
            fact_items = []
            for topic, fact_id in facts:
                label = topic or "事实"
                if len(fact_id) > 24:
                    fact_items.append(f'<li>{_html(label)}（fact_id 已折叠）</li>')
                else:
                    fact_items.append(f'<li>{_html(label)}（<span class="tag-en">{_html(fact_id)}</span>）</li>')
            parts.append(f'<article class="resume-card"><h3>{_tag_html(tag, glossary)}</h3>'
                         f'<ul class="fact-list">{"".join(fact_items)}</ul></article>')
        parts.append("</div>")
        long_ids = [(tag, fact_id) for tag, facts in view["resume_items"]
                    for _, fact_id in facts if len(fact_id) > 24]
        if long_ids:
            parts.append("<details><summary>查看长事实 ID</summary>"
                         + _html_table(("标签", "fact_id"), [
                             (_tag_display(tag, glossary), fact_id) for tag, fact_id in long_ids])
                         + "</details>")
    else:
        parts.append("<p>没有可基于现有高需求强证据标签生成的简历调整方向。</p>")
    parts.append("</div></section>")

    parts.append("</main>")
    parts.append('<footer class="report-footer" aria-labelledby="s8"><div class="wrap footer-grid"><div>')
    parts.append('<p class="section-index">08 / LIMITATIONS</p>')
    parts.append('<h2 id="s8">8. 局限与下一步</h2>')
    parts.append('<p>本报告只描述当前筛选到的已采集岗位样本；标签质量受词表与抽取覆盖影响。'
                 '可补充更多目标岗位样本，并通过 resume-interview 确认事实后再调整简历。</p>')
    parts.append('</div><div><h3>统计口径</h3><ul>')
    parts.append('<li>仅代表已采集样本，不代表全市场；没有投递或面试结果数据。</li>')
    parts.append(f'<li>标签占比分母为语料使用数 {_html(corpus.jobs_used)}；'
                 '抽取失败条目不计入标签出现次数，但仍保留在语料分母中。</li>')
    parts.append('</ul><p class="footer-disclaimer">本报告由程序按当前统计确定性生成，引用事实前请与本人确认。</p>')
    parts.append("</div></div></footer>")
    parts.append("</body></html>")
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
_MODEL_HTML_TAGS = frozenset({
    "html", "head", "title", "meta", "body", "main", "header", "footer", "nav",
    "section", "article", "aside", "figure", "figcaption", "div", "span",
    "h1", "h2", "h3", "h4", "p",
    "a", "strong", "em", "b", "i", "small", "br", "hr", "ul", "ol", "li",
    "table", "thead", "tbody", "tr", "th", "td", "details", "summary", "style", "pre",
    "svg", "g", "path", "circle", "rect", "line", "polyline", "polygon", "text",
})
_MODEL_HTML_ATTRIBUTES = frozenset({
    "charset", "name", "content", "class", "id", "lang", "title", "role",
    "aria-label", "aria-hidden",
    "aria-labelledby",
    "href", "style", "viewbox", "xmlns", "width", "height", "x", "y", "x1", "x2",
    "y1", "y2", "cx", "cy", "r", "d", "points", "fill", "stroke", "stroke-width",
    "stroke-dasharray", "stroke-linecap", "text-anchor", "font-size", "rx",
    "colspan", "rowspan",
    "scope", "open",
})
_MAX_MODEL_HTML_BYTES = 400 * 1024


def _unsafe_css(value: str) -> bool:
    """移除 CSS 注释并解码转义后，检查资源加载和导入语法。"""

    without_comments = re.sub(r"/\*.*?\*/", "", value, flags=re.DOTALL)

    def decode_escape(match: re.Match[str]) -> str:
        """把 CSS 十六进制或单字符转义还原为其解析字符。"""

        if match.group(1):
            codepoint = int(match.group(1), 16)
            return chr(codepoint) if codepoint <= 0x10FFFF else " "
        return match.group(2) or " "

    normalized = re.sub(r"\\([0-9a-fA-F]{1,6})\s?|\\(.)", decode_escape, without_comments)
    return bool(re.search(r"@\s*import\b|url\s*\(", normalized, re.IGNORECASE))


class _ModelHtmlValidator(HTMLParser):
    """解析模型 HTML 并拒绝不在页面展示合同内的标签、属性或资源引用。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.error: str | None = None
        self.in_style = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """校验标签及已由 HTMLParser 解码的属性值。"""

        self._validate_tag(tag, attrs)
        self.in_style = tag == "style"

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """校验自闭合标签，与普通开始标签使用相同白名单。"""

        self._validate_tag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        """跟踪样式块边界以检查其中的 CSS。"""

        if tag == "style":
            self.in_style = False

    def handle_data(self, data: str) -> None:
        """拒绝可加载外部资源或执行导入的 CSS 声明。"""

        if self.in_style and _unsafe_css(data):
            self.error = "html_external_resource"

    def _validate_tag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """校验一个标签及其属性值；错误原因保持为稳定的 HTML 合同码。"""

        if self.error:
            return
        if tag not in _MODEL_HTML_TAGS:
            self.error = "html_forbidden_tag" if tag in _FORBIDDEN_TAGS else "html_disallowed_tag"
            if any(name.lower() in {"src", "href"} for name, _ in attrs):
                self.error = "html_external_resource"
            return
        seen: set[str] = set()
        for name, value in attrs:
            name = name.lower()
            if name in seen or name.startswith("on") or name not in _MODEL_HTML_ATTRIBUTES:
                self.error = "html_disallowed_attribute"
                return
            seen.add(name)
            decoded = value or ""
            if name in {"href", "src"}:
                if name != "href" or not decoded.startswith("#"):
                    self.error = "html_external_resource"
                    return
            if name == "style" and _unsafe_css(decoded):
                self.error = "html_external_resource"
                return
            if name == "charset" and (tag != "meta" or decoded.lower() != "utf-8"):
                self.error = "html_disallowed_attribute"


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
    validator = _ModelHtmlValidator()
    try:
        validator.feed(html)
        validator.close()
    except Exception:
        return "html_unbalanced"
    if validator.error:
        return validator.error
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
