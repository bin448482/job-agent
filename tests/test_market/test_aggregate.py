"""验证需求聚合、趋势门槛和画像缺口矩阵。"""

from __future__ import annotations

import unittest

from llm.market_extract import JobExtraction, MarketRequirementOutput, ProfileTag, ProfileTagMap
from market.aggregate import TagCooccurrence, TagDemand, aggregate_tags, cooccurrence, demand_level, gap_matrix, time_bucket_stats


def extraction(job_id: int, *requirements: tuple[str, str]) -> JobExtraction:
    """构造不含外部数据的合成职位抽取。"""
    return JobExtraction(
        job_id=job_id, jd_hash=f"sha256:{job_id:064x}", taxonomy_version="v0",
        requirements=[MarketRequirementOutput(tag=tag, type=kind, evidence_quote=f"虚构要求{tag}") for tag, kind in requirements],
    )


class AggregateTests(unittest.TestCase):
    """覆盖纯确定性聚合函数和计划中的业务阈值。"""

    def test_tag_counts_shares_types_and_per_job_deduplication(self) -> None:
        """重复标签每职位只计一次，must/nice 分别按职位计算。"""
        rows = [extraction(1, ("python", "nice"), ("python", "must"), ("cache", "must")), extraction(2, ("python", "nice"))]
        result = aggregate_tags(rows, 4)
        self.assertEqual(result[0].tag, "python")
        self.assertEqual((result[0].job_count, result[0].must_count, result[0].nice_count, result[0].share), (2, 1, 1, 0.5))
        self.assertEqual(result[1].share, 0.25)

    def test_cooccurrence_is_unique_per_job_and_sorted(self) -> None:
        """同职位组合只计一次，结果按共同出现数和组合字典序排列。"""
        rows = [extraction(1, ("cache", "must"), ("python", "nice"), ("python", "must")), extraction(2, ("cache", "nice"), ("python", "must"))]
        self.assertEqual(cooccurrence(rows), (TagCooccurrence(("cache", "python"), 2),))

    def test_demand_thresholds_for_twenty_and_one_hundred_jobs(self) -> None:
        """二十与一百样本分别按 max(5, ceil(.15N)) / max(3, ceil(.08N)) 判级。"""
        self.assertEqual([demand_level(n, 20) for n in (5, 3, 2)], ["high", "medium", "low"])
        self.assertEqual([demand_level(n, 100) for n in (15, 8, 7)], ["high", "medium", "low"])

    def test_time_buckets_insufficient_then_ok(self) -> None:
        """月份或桶样本不足时不给统计；达到自定义门槛后输出计数表。"""
        rows = [extraction(i, ("python", "must")) for i in range(1, 7)]
        times = {i: f"2026-{((i - 1) // 2) + 1:02d}-12T10:00:00+08:00" for i in range(1, 7)}
        insufficient = time_bucket_stats(rows[:2], times, min_buckets=3, min_jobs_per_bucket=2, min_tag_mentions=1)
        self.assertEqual(insufficient.status, "insufficient")
        self.assertIn("insufficient_buckets", insufficient.reasons)
        enough = time_bucket_stats(rows, times, min_buckets=3, min_jobs_per_bucket=2, min_tag_mentions=2)
        self.assertEqual(enough.status, "ok")
        self.assertEqual([bucket.jobs for bucket in enough.buckets], [2, 2, 2])
        self.assertEqual(enough.tags, ("python",))
        sparse = [*rows, extraction(7, ("rare", "nice"))]
        sparse_times = {**times, 7: "2026-01-12T10:00:00+08:00"}
        tag_insufficient = time_bucket_stats(sparse, sparse_times, min_buckets=3, min_jobs_per_bucket=1, min_tag_mentions=2)
        self.assertEqual(tag_insufficient.status, "insufficient")
        self.assertIn("insufficient_tag_mentions", tag_insufficient.reasons)

    def test_gap_matrix_priorities_and_sorting(self) -> None:
        """缺口按 P0/P1/P2、计数降序与标签升序排列并遵循建议合同。"""
        demands = [
            TagDemand("a_missing", 8, 8, 0, .8),
            TagDemand("b_partial", 7, 7, 0, .7),
            TagDemand("c_strong", 2, 2, 0, .2),
            TagDemand("d_none", 4, 4, 0, .4),
        ]
        mapping = ProfileTagMap(profile_revision=1, taxonomy_version="v0", tags=[
            ProfileTag(tag="b_partial", fact_ids=["fake_fact"], strength="partial"),
            ProfileTag(tag="c_strong", fact_ids=["fake_fact"], strength="strong"),
        ])
        result = gap_matrix(demands, mapping)
        self.assertEqual([(item.tag, item.priority) for item in result], [
            ("a_missing", "P0"), ("b_partial", "P1"), ("d_none", "P1"), ("c_strong", "P2"),
        ])
        self.assertEqual(result[0].action, "优先补强")


if __name__ == "__main__":
    unittest.main()
