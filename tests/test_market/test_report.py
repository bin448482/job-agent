"""验证 Job Supervisor 市场报告的结构、转义和确定性。"""

from __future__ import annotations

import unittest

from llm.market_extract import JobExtraction, MarketRequirementOutput, ProfileTag, ProfileTagMap
from market.aggregate import GapItem, TagCooccurrence, TagDemand, TimeBucketResult
from market.corpus import CorpusFilter, CorpusRecord, CorpusResult
from market.report import render_market_report, render_single_job_report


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


if __name__ == "__main__":
    unittest.main()
