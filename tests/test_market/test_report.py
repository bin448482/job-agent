"""验证 Job Supervisor 市场报告的结构、转义和确定性。"""

from __future__ import annotations

import json
import re
import unittest

from llm.market_extract import JobExtraction, MarketRequirementOutput, ProfileTag, ProfileTagMap
from market.aggregate import GapItem, TagCooccurrence, TagDemand, TimeBucketResult
from market.corpus import CorpusFilter, CorpusRecord, CorpusResult
from market.report import (
    _boxes_overlap, _svg_text_width, build_report_brief, render_market_report,
    render_market_report_html, render_single_job_report, verify_model_html,
)


def corpus(count: int = 20) -> CorpusResult:
    """创建包含纯虚构记录的报告语料元数据。"""

    records = tuple(CorpusRecord(i + 1, str(i), "boss", "虚构岗位", "虚构机构", "虚构地区", None,
                                 f"2026-01-{(i % 28) + 1:02d}", "2026-01-01", "虚构职位说明")
                   for i in range(count))
    return CorpusResult(records, count + 2, count, 1, 1, {"start": "2026-01-01", "end": "2026-02-01"},
                        {"boss": count}, CorpusFilter(title_contains=("后端|服务",)), (), None)


class MarketReportTests(unittest.TestCase):
    """验证报告模板只渲染传入程序数据且每次输出稳定。"""

    def test_market_template_sections_counts_matrix_priorities_and_escaping(self) -> None:
        """市场报告包含 0–8 节、计数占比、矩阵和原样优先级。"""
        demands = (TagDemand("backend|api", 12, 8, 4, .6), TagDemand("cache", 3, 2, 1, .15))
        gaps = (GapItem("backend|api", 12, "high", "none", "P0", "优先补强"),
                GapItem("cache", 3, "medium", "partial", "P1", "补强或简历突出"))
        profile = ProfileTagMap(profile_revision=3, taxonomy_version="v0", tags=[
            ProfileTag(tag="cache", fact_ids=["fake_fact"], strength="partial")])
        stats = {"tags": demands, "cooccurrence": (TagCooccurrence(("backend|api", "cache"), 3),),
                 "time_buckets": TimeBucketResult("insufficient", ("insufficient_buckets",), (), ()),
                 "salary": {"status": "not_enabled"}}
        result = render_market_report(corpus(), stats, gaps, profile)
        self.assertEqual([f"## {i}." in result for i in range(9)], [True] * 9)
        self.assertIn("| backend\\|api | 12 | 60.0% | 8 | 4 |", result)
        self.assertIn("backend\\|api", result)
        self.assertIn("| 画像缺失/薄弱 | backend\\|api |", result)
        self.assertIn("| P0 | backend\\|api |", result)
        self.assertIn("样本不足", result)
        self.assertIn("仅代表已采集样本", result)
        self.assertIn("画像映射：本次生成；profile revision 3；词表 v0", result)
        self.assertEqual(result.encode(), render_market_report(corpus(), stats, gaps, profile).encode())

    def test_report_marks_cached_mapping_source_without_mapping_contents(self) -> None:
        """报告标注缓存来源和版本，不展开映射正文。"""
        profile = ProfileTagMap(profile_revision=8, taxonomy_version="v2", tags=[])
        output = render_market_report(corpus(), {}, (), profile, mapping_source="cache")
        self.assertIn("画像映射：缓存命中；profile revision 8；词表 v2", output)

    def test_single_job_report_has_no_market_statistics(self) -> None:
        """单 JD 模板只列要求、证据 ID、调整方向和技能建议。"""
        extraction = JobExtraction(job_id=1, jd_hash="sha256:" + "0" * 64, taxonomy_version="v0",
                                   requirements=[MarketRequirementOutput(tag="backend_api", type="must", evidence_quote="虚构要求")])
        profile = ProfileTagMap(profile_revision=1, taxonomy_version="v0", tags=[
            ProfileTag(tag="backend_api", fact_ids=["fake_fact"], strength="strong")])
        output = render_single_job_report(extraction, profile, CorpusRecord(
            1, "fake", "boss", "虚构岗位", "虚构机构", "虚构地区", None, "2026-01-01", "2026-01-01", "虚构要求"))
        self.assertIn("JD 要求清单", output)
        self.assertIn("逐条证据映射", output)
        self.assertIn("fake_fact", output)
        self.assertIn("技能建议", output)
        self.assertNotIn("时间变化", output)
        self.assertNotIn("薪资", output)

    def test_market_report_separates_level_and_domain_tables_and_shows_fact_topics(self) -> None:
        """级别与领域表独立分段，调整方向仅显示已有事实主题和 ID。"""
        profile = ProfileTagMap(profile_revision=1, taxonomy_version="v0", tags=[
            ProfileTag(tag="backend_api", fact_ids=["fake_fact", "topic_missing"], strength="strong")])
        gaps = (GapItem("backend_api", 8, "high", "strong", "P2", "结合事实突出"),)
        stats = {"seniority": [("高级", 8)], "domain": [("支付", 6)]}
        output = render_market_report(corpus(), stats, gaps, profile,
                                     fact_topics={"fake_fact": "虚构技能主题"})
        level_header = "| 级别 | 职位数 |"
        domain_header = "| 领域 | 职位数 |"
        self.assertIn(level_header + "\n| --- | --- |\n| 高级 | 8 |\n\n" + domain_header,
                      output)
        self.assertNotIn("| 高级 | 8 |\n| 领域 |", output)
        self.assertIn("虚构技能主题（fake_fact）", output)
        self.assertIn("topic_missing", output)

        without_topics = render_market_report(corpus(), stats, gaps, profile)
        self.assertIn("fake_fact", without_topics)
        self.assertNotIn("虚构技能主题（fake_fact）", without_topics)

    def test_html_report_is_self_contained_with_inline_svg_charts(self) -> None:
        """HTML 报告包含 0–8 节、暖米色编辑部视觉、内联 SVG 且不引用外部资源。"""
        demands = (TagDemand("backend|api", 12, 8, 4, .6), TagDemand("cache", 3, 2, 1, .15))
        gaps = (GapItem("backend|api", 12, "high", "none", "P0", "优先补强"),
                GapItem("cache", 3, "medium", "partial", "P1", "补强或简历突出"))
        profile = ProfileTagMap(profile_revision=3, taxonomy_version="v0", tags=[
            ProfileTag(tag="cache", fact_ids=["fake_fact"], strength="partial")])
        stats = {"tags": demands, "cooccurrence": (TagCooccurrence(("backend|api", "cache"), 3),),
                 "time_buckets": TimeBucketResult("insufficient", ("insufficient_buckets",), (), ())}
        result = render_market_report_html(corpus(), stats, gaps, profile)
        titles = ("0. 样本说明", "1. 需求分布", "2. 常见组合", "3. 时间变化",
                  "4. 薪资 / 级别 / 领域", "5. 你的位置", "6. 优先补强",
                  "7. 简历调整方向", "8. 局限与下一步")
        for section, title in enumerate(titles):
            self.assertIn(f'<h2 id="s{section}">{title}</h2>', result)
            self.assertIn(f'href="#s{section}"', result)
        self.assertIn("#f6f3ec", result)
        self.assertIn("#0d5c52", result)
        self.assertIn('class="site-header"', result)
        self.assertIn('<footer class="report-footer"', result)
        self.assertIn(
            '<h1 id="report-title"><span class="title-line">样本池岗位需求与</span>'
            '<span class="title-line">个人差距报告</span>'
            '<span class="subtitle">岗位标签需求、共现组合与画像证据分布</span></h1>',
            result)
        self.assertIn(".cover h1 .title-line{display:block}", result)
        self.assertIn("text-wrap:balance", result)
        self.assertNotIn(".cover h1 span{", result)
        self.assertEqual(result.count("<svg"), 2)
        self.assertIn("aria-label=", result)
        self.assertIn("高频门槛", result)
        for forbidden in ("<script", "<iframe", "<img", "<link", "http://", "https://",
                          "@import", "url("):
            self.assertNotIn(forbidden, result)
        self.assertIn("backend|api", result)
        self.assertIn("60.0%", result)
        self.assertIn("样本不足", result)
        self.assertIsNone(verify_model_html(result, build_report_brief(corpus(), stats, gaps, profile)))
        self.assertEqual(result.encode(), render_market_report_html(corpus(), stats, gaps, profile).encode())

    def test_model_html_parser_rejects_active_attributes_and_resources(self) -> None:
        """解析后的白名单拒绝事件处理器、实体 URL、协议相对地址与危险 CSS。"""

        profile = ProfileTagMap(profile_revision=1, taxonomy_version="v0", tags=[])
        brief = build_report_brief(corpus(), {}, (), profile)
        valid = render_market_report_html(corpus(), {}, (), profile)
        self.assertIsNone(verify_model_html(valid, brief))
        attacks = (
            (valid.replace("<body", '<body ONLOAD="alert(1)"', 1), "html_disallowed_attribute"),
            (valid.replace("<body", "<body onerror='alert(1)'", 1), "html_disallowed_attribute"),
            (valid.replace("<body", "<body onload=alert(1)", 1), "html_disallowed_attribute"),
            (valid.replace("<body", '<body><a href="&#104;ttps://evil.invalid">', 1),
             "html_external_resource"),
            (valid.replace('href="#s0"', 'href="//evil.invalid/path"', 1),
             "html_external_resource"),
            (valid.replace("</style>", "body{background:url(https://evil.invalid/x)}</style>", 1),
             "html_external_resource"),
            (valid.replace("</style>", "@import 'https://evil.invalid/x';</style>", 1),
             "html_external_resource"),
            (valid.replace("</style>", "body{background:u\\72l(https://evil.invalid/x)}</style>", 1),
             "html_external_resource"),
            (valid.replace("<body", '<body><img src="/local.png" onerror="x">', 1),
             "html_external_resource"),
        )
        for candidate, expected in attacks:
            with self.subTest(expected=expected, candidate=candidate[:100]):
                self.assertEqual(verify_model_html(candidate, brief), expected)

    def test_html_section_four_omits_empty_salary_level_and_domain_blocks(self) -> None:
        """第 4 节直接展示紧凑计数，单次项仅在混合计数且较多时折叠，无数据不写占位。"""
        profile = ProfileTagMap(profile_revision=1, taxonomy_version="v0", tags=[])

        def section(stats: dict) -> str:
            output = render_market_report_html(corpus(), stats, (), profile)
            self.assertIsNone(verify_model_html(output, build_report_brief(corpus(), stats, (), profile)))
            area = output.split('<h2 id="s4">', 1)[1].split("</h2>", 1)[1]
            return area.split('<section class="block" aria-labelledby="s5"', 1)[0]

        empty = section({})
        for placeholder in ("薪资", "级别", "领域", "未启用", "样本不足", "占位"):
            self.assertNotIn(placeholder, empty)

        level_only = section({"seniority": [("高级", 8)], "salary": {"status": "not_enabled"}})
        self.assertIn("高级", level_only)
        self.assertIn("级别", level_only)
        self.assertIn('class="count-grid"', level_only)
        self.assertNotIn("薪资", level_only)
        self.assertNotIn("领域", level_only)
        self.assertNotIn("<details>", level_only)

        singleton_domain = section({
            "domain": [("支付", 1), ("电商", 1), ("金融", 1), ("物流", 1), ("医疗", 1)]
        })
        for name in ("支付", "电商", "金融", "物流", "医疗"):
            self.assertIn(name, singleton_domain)
        self.assertIn('class="count-grid"', singleton_domain)
        self.assertNotIn("查看仅出现 1 次的领域", singleton_domain)
        self.assertNotIn("<details>", singleton_domain)
        self.assertNotIn("查看仅出现 1 次的级别", singleton_domain)

        mixed = section({
            "seniority": [("高级", 5), ("初级", 1), ("实习", 1), ("顾问", 1), ("总监", 1)],
            "domain": [("支付", 6), ("电商", 1)],
        })
        self.assertIn("高级", mixed)
        self.assertIn(
            '<details><summary>查看仅出现 1 次的级别</summary><ul class="count-grid">', mixed)
        self.assertLess(mixed.index("高级"), mixed.index("查看仅出现 1 次的级别"))
        self.assertLess(mixed.index("查看仅出现 1 次的级别"), mixed.index("初级"))
        self.assertNotIn("查看仅出现 1 次的领域", mixed)
        domain_panel = mixed.split('<h3 class="panel-title">领域</h3>', 1)[1]
        self.assertIn("支付", domain_panel)
        self.assertIn("电商", domain_panel)
        self.assertNotIn("<details>", domain_panel)

        salary_ok = section({"salary": {"status": "ok", "sample": 10, "range": "20-30k"}})
        self.assertIn('<h3 class="panel-title">薪资</h3>', salary_ok)
        self.assertIn("20-30k", salary_ok)

    def test_html_count_cards_keep_long_level_names_readable(self) -> None:
        """第 4 节计数卡最小列宽容纳 7 字级别名，数字不折行，超长名仍可安全换行。"""
        profile = ProfileTagMap(profile_revision=1, taxonomy_version="v0", tags=[])
        result = render_market_report_html(
            corpus(), {"seniority": [("核心技术负责人", 12), ("高级后端工程师", 9)]}, (), profile)
        self.assertIn('<span class="count-name">核心技术负责人</span>', result)
        grid = re.search(r"\.count-grid\{([^}]*)\}", result)
        self.assertIsNotNone(grid)
        min_column = re.search(r"minmax\((\d+)px", grid.group(1))
        self.assertIsNotNone(min_column)
        self.assertGreaterEqual(int(min_column.group(1)), 150)
        self.assertIn("white-space:nowrap", re.search(r"\.count-value\{([^}]*)\}", result).group(1))
        self.assertIn("overflow-wrap:anywhere", re.search(r"\.count-name\{([^}]*)\}", result).group(1))

    def test_html_evidence_matrix_labels_avoid_overlap_without_dropping_tags(self) -> None:
        """第 5 节散点图在相同需求岗位数下错开标签且保留全部数据标签与横坐标。"""
        tags = ("message_queue", "distributed_systems", "backend_api", "kubernetes",
                "database", "cache")
        gaps = tuple(GapItem(tag, 10, "high", "none", "P1", "补强") for tag in tags)
        profile = ProfileTagMap(profile_revision=1, taxonomy_version="v0", tags=[])
        result = render_market_report_html(corpus(), {}, gaps, profile)
        marker = result.index("需求岗位数与画像证据级别矩阵")
        start = result.rindex("<svg", 0, marker)
        svg = result[start:result.index("</svg>", start)]
        labels = re.findall(
            r'<text x="([\d.]+)" y="([\d.]+)" font-size="10" text-anchor="(\w+)" '
            r'fill="#58625d">([^<]+)</text>', svg)
        self.assertEqual(sorted(text for *_, text in labels), sorted(tags))
        boxes = []
        for x, y, anchor, text in labels:
            x, y = float(x), float(y)
            width = _svg_text_width(text, font_size=10)
            boxes.append((text, (x - width, y - 14, x, y - 2) if anchor == "end"
                          else (x, y - 14, x + width, y - 2)))
        for index, (first, first_box) in enumerate(boxes):
            for second, second_box in boxes[index + 1:]:
                self.assertFalse(_boxes_overlap(first_box, second_box),
                                 msg=f"标签重叠：{first} / {second}")
        circles = re.findall(r'<circle cx="([\d.]+)" cy="[\d.]+" r="4"', svg)
        self.assertEqual(len(circles), len(tags))
        self.assertEqual(len(set(circles)), 1)

    def test_html_print_accessibility_and_motion_contract(self) -> None:
        """打印去除阴影、打印保留章节整体，页面提供跳转/聚焦/无障碍语义且无动画或渐变。"""
        result = render_market_report_html(
            corpus(), {"tags": (TagDemand("backend|api", 12, 8, 4, .6),)}, (),
            ProfileTagMap(profile_revision=1, taxonomy_version="v0", tags=[]))
        self.assertIn("@media print", result)
        self.assertIn("box-shadow:none", result)
        self.assertIn(":focus-visible", result)
        self.assertIn('class="skip-link"', result)
        self.assertIn('aria-labelledby="report-title"', result)
        self.assertIn("overflow-x:clip", result)
        self.assertIn("@media (max-width:980px)", result)
        self.assertIn("@media (max-width:640px)", result)
        self.assertIn(".table-wrap{overflow-x:auto", result)
        self.assertNotIn("gradient", result.lower())
        self.assertNotIn("animation", result.lower())

    def test_html_pair_insights_glossary_and_matrix_are_readable_and_verifiable(self) -> None:
        """程序 HTML 用释义卡片解释组合、折叠长明细且仍满足页面校验合同。"""
        corpus_data, stats, gaps, profile = ModelHtmlBriefTests().payload()
        stats = dict(stats)
        stats["cooccurrence"] = (
            TagCooccurrence(("backend|api", "cache"), 8),
            TagCooccurrence(("backend|api", "database"), 6),
            TagCooccurrence(("cache", "database"), 4),
            TagCooccurrence(("backend|api", "testing"), 2),
        )
        glossary = {
            "backend|api": {"label_zh": "后端接口", "hint_zh": "涉及服务端接口。"},
            "cache": {"label_zh": "缓存", "hint_zh": "涉及缓存管理。"},
            "database": {"label_zh": "数据库", "hint_zh": "涉及数据存取。"},
            "testing": {"label_zh": "测试", "hint_zh": "涉及软件验证。"},
        }
        result = render_market_report_html(corpus_data, stats, gaps, profile, glossary=glossary)
        brief = build_report_brief(corpus_data, stats, gaps, profile, glossary=glossary)
        self.assertIn("最常见组合为", result)
        self.assertIn("backend|api + cache", result)
        self.assertIn("后端接口 + 缓存", result)
        self.assertIn("同一岗位描述中同时出现了这些技能标签", result)
        self.assertIn("查看其余组合明细", result)
        self.assertIn("backend|api（后端接口）", result)
        self.assertIn('<div class="quad hot">', result)
        self.assertIn("#fef3f2", result)
        self.assertIn("#f5c2bd", result)
        self.assertIn('<article class="action-card p0">', result)
        self.assertEqual(result.count("<h2 id=\"s"), 9)
        self.assertNotIn("<script", result)
        self.assertNotIn("https://", result)
        self.assertIsNone(verify_model_html(result, brief))

    def test_html_report_escapes_tag_text(self) -> None:
        """HTML 报告转义标签与建议文本中的尖括号，不把它们当标记解析。"""
        gaps = (GapItem("<script>tag", 6, "high", "none", "P0", "a & b"),)
        profile = ProfileTagMap(profile_revision=1, taxonomy_version="v0", tags=[])
        stats = {"tags": (TagDemand("<script>tag", 6, 6, 0, .3),)}
        result = render_market_report_html(corpus(), stats, gaps, profile)
        self.assertIn("&lt;script&gt;tag", result)
        self.assertIn("a &amp; b", result)
        self.assertNotIn("<script>", result)


class ModelHtmlBriefTests(unittest.TestCase):
    """验证交给模型的统计摘要与模型页面的确定性校验。"""

    sections = ("0. 样本说明", "1. 需求分布", "2. 常见组合", "3. 时间变化",
                "4. 薪资 / 级别 / 领域", "5. 你的位置", "6. 优先补强",
                "7. 简历调整方向", "8. 局限与下一步")

    def payload(self):
        """构造包含标签、缺口和强证据事实的合成输入。"""

        demands = (TagDemand("backend|api", 12, 8, 4, .6), TagDemand("cache", 3, 2, 1, .15))
        gaps = (GapItem("backend|api", 12, "high", "none", "P0", "优先补强"),
                GapItem("cache", 3, "medium", "strong", "P2", "结合事实突出"))
        profile = ProfileTagMap(profile_revision=3, taxonomy_version="v0", tags=[
            ProfileTag(tag="cache", fact_ids=["fake_fact"], strength="strong")])
        stats = {"tags": demands, "cooccurrence": (TagCooccurrence(("backend|api", "cache"), 3),),
                 "time_buckets": TimeBucketResult("insufficient", ("insufficient_buckets",), (), ()),
                 "extraction": {"succeeded": 20, "failed_jobs": 0, "error_codes": []}}
        return corpus(), stats, gaps, profile

    def page(self, brief: dict) -> str:
        """按摘要生成一个通过校验的最小页面。"""

        return ("<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\"></head><body>"
                + "".join(f"<h2>{name}</h2>" for name in self.sections)
                + f"<pre>{json.dumps(brief, ensure_ascii=False)}</pre></body></html>")

    def test_brief_carries_counts_and_omits_position_text(self) -> None:
        """摘要提供渲染所需数字并明确不含职位、公司或岗位正文。"""
        brief = build_report_brief(*self.payload())
        self.assertEqual(brief["meta"]["jobs_used"], 20)
        self.assertEqual(brief["meta"]["high_demand_threshold"], 5)
        self.assertEqual(brief["tags"][0], {"tag": "backend|api", "jobs": 12, "share": "60.0%",
                                            "must": 8, "nice": 4})
        self.assertEqual([item["priority"] for item in brief["gaps"]], ["P0", "P2"])
        self.assertEqual(brief["resume"][0]["facts"], [{"topic": "", "fact_id": "fake_fact"}])
        self.assertEqual(brief["trend"]["status"], "insufficient")
        self.assertEqual(brief["glossary"]["backend|api"], {"label_zh": "backend|api", "hint_zh": ""})
        self.assertEqual(brief["display"]["tag_count"], 2)
        self.assertEqual(brief["display"]["pair_count"], 1)
        self.assertEqual(brief["display"]["p0_count"], 1)
        self.assertEqual(brief["display"]["p2_count"], 1)
        self.assertEqual(brief["display"]["resume_count"], 1)
        self.assertEqual(brief["display"]["trend_reason_text"], "可用时间桶不足")
        self.assertEqual(brief["pair_insights"][0]["priority_tags"], ["backend|api"])
        self.assertEqual(brief["priority_pair_links"], [{
            "tag": "backend|api", "priority": "P0", "pairs": [{"pair": "backend|api + cache", "jobs": 3}]
        }])
        serialized = json.dumps(brief, ensure_ascii=False)
        self.assertNotIn("虚构职位说明", serialized)
        self.assertNotIn("虚构机构", serialized)

    def test_verification_accepts_complete_page(self) -> None:
        """完整页面通过校验并保持确定性。"""
        brief = build_report_brief(*self.payload())
        self.assertIsNone(verify_model_html(self.page(brief), brief))

    def test_verification_rejects_incomplete_or_unsafe_pages(self) -> None:
        """缺节、缺数字、带脚本、外链或未闭合的页面分别返回稳定原因。"""
        brief = build_report_brief(*self.payload())
        page = self.page(brief)
        cases = {
            "html_empty": "",
            "html_not_document": "<html><body>缺少必需内容</body></html>",
            "html_forbidden_tag": page.replace("<pre>", "<script></script><pre>"),
            "html_external_resource": page.replace("<pre>", "<img src=\"https://example.invalid/x.png\"><pre>"),
            "html_unbalanced": page.replace("</body></html>", ""),
            "html_missing_section": page.replace("8. 局限与下一步", "下一步"),
            "html_missing_fact": page.replace("backend|api", "其他"),
        }
        for expected, candidate in cases.items():
            self.assertEqual(expected, verify_model_html(candidate, brief))


if __name__ == "__main__":
    unittest.main()
