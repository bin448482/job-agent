"""覆盖市场黄金集评分、确定性管线和门槛合同。"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from evals.market.scoring import score_extraction, score_pipeline, score_profile, score_round
from llm.market_extract import JobExtraction, MarketRequirementOutput, ProfileTagMap
from market.aggregate import aggregate_tags, gap_matrix


ROOT = Path(__file__).resolve().parents[2]


class MarketEvalScoringTests(unittest.TestCase):
    """验证评分纯函数在正确、错误及边界输入上的业务结果。"""

    @classmethod
    def setUpClass(cls) -> None:
        """载入提交的纯合成黄金集供本类重复断言使用。"""

        cls.golden = json.loads((ROOT / "tests" / "testdata" / "market_golden.json").read_text(encoding="utf-8"))

    def test_golden_schema_and_taxonomy_tags(self) -> None:
        """黄金集须含 20 个抽取案例、6 个画像案例和存在的 v0 标签。"""

        self.assertIs(self.golden["synthetic_only"], True)
        self.assertEqual(len(self.golden["extraction_cases"]), 20)
        self.assertEqual(len(self.golden["profile_cases"]), 6)
        taxonomy = json.loads((ROOT / "llm" / "skill_taxonomy.json").read_text(encoding="utf-8"))
        known = {item["tag"] for item in taxonomy["tags"]}
        self.assertTrue(all(row["tag"] in known for case in self.golden["extraction_cases"] for row in case["expected"]["tags"]))

    def test_extraction_scores_tags_type_citation_and_forbidden(self) -> None:
        """抽取分数分别反映标签、must/nice、引用和禁止标签违规。"""

        case = self.golden["extraction_cases"][0]
        expected = case["expected"]["tags"]
        exact = {"requirements": expected, "unmapped": case["expected"]["allowed_unmapped"]}
        score = score_extraction(case, exact)
        self.assertEqual(score["tags"]["f1"], 1)
        self.assertEqual(score["type_accuracy"], 1)
        self.assertEqual(score["citation_valid_rate"], 1)
        self.assertEqual(score["expected_tag_types"], [{"tag": row["tag"], "type": row["type"]} for row in expected])
        self.assertEqual(score["actual_tag_types"], [{"tag": row["tag"], "type": row["type"]} for row in expected])
        wrong = {"requirements": [{**expected[0], "type": "nice" if expected[0]["type"] == "must" else "must", "evidence_quote": "不是原文"}], "unmapped": []}
        wrong_score = score_extraction(case, wrong)
        self.assertEqual(wrong_score["type_accuracy"], 0)
        self.assertEqual(wrong_score["citation_valid_rate"], 0)

    def test_allowed_expectations_and_omitted_optional_fields(self) -> None:
        """允许值列表按任一命中计分，未声明的可选字段不进入分母。"""

        case = {"jd_text": "必须熟悉 API", "expected": {
            "tags": [{"tag": "backend_api", "type_allowed": ["must", "nice"], "evidence_quote": "必须熟悉 API"}],
        }}
        scored = score_extraction(case, {"requirements": [{"tag": "backend_api", "type": "nice", "evidence_quote": "必须熟悉 API"}], "role_family": "平台工程"})
        self.assertEqual(scored["type_accuracy"], 1)
        self.assertEqual(scored["optional_accuracy"], 1)
        self.assertEqual(scored["optional_fields"], 0)
        self.assertEqual(scored["expected_tag_types"][0]["type"], ["must", "nice"])
        omitted = score_extraction({"jd_text": "无可选字段", "expected": {"tags": []}}, {"requirements": [], "unmapped": []})
        self.assertEqual(omitted["optional_accuracy"], 1)
        self.assertEqual(omitted["optional_fields"], 0)

        role_family_ignored = score_extraction(
            {"jd_text": "必须熟悉 API", "expected": {"tags": [], "role_family": "后端开发"}},
            {"requirements": [], "role_family": "安全研发"},
        )
        self.assertEqual(role_family_ignored["optional_fields"], 0)

        profile_case = {"entries": [{"id": "f1"}], "expected": {"tags": [{
            "tag": "python", "strength": "partial", "allowed_strengths": ["partial", "strong"], "fact_ids": ["f1"],
        }]}}
        profile_score = score_profile(profile_case, {"tags": [{"tag": "python", "strength": "strong", "fact_ids": ["f1"]}]})
        self.assertEqual(profile_score["strength_accuracy"], 1)

    def test_profile_fact_id_legality_is_hard_scored(self) -> None:
        """画像映射评分识别标签缺失与不属于输入的 fact_id。"""

        case = self.golden["profile_cases"][0]
        invalid = {"tags": [{"tag": case["expected"]["tags"][0]["tag"], "strength": "strong", "fact_ids": ["foreign"]}]}
        score = score_profile(case, invalid)
        self.assertEqual(score["fact_id_valid_rate"], 0)
        self.assertEqual(score["invalid_fact_ids"], 1)
        self.assertLess(score["tags"]["recall"], 1)

    def test_forbidden_and_unmapped_cases_are_scored(self) -> None:
        """禁止标签违规被计数，明确不可映射内容进入 unmapped 评分。"""

        case = self.golden["extraction_cases"][2]
        expected = case["expected"]
        forbidden = expected["forbidden_tags"][0]
        actual = {"requirements": [*expected["tags"], {"tag": forbidden, "type": "nice", "evidence_quote": case["jd_text"][:5]}],
                  "unmapped": expected["allowed_unmapped"]}
        score = score_extraction(case, actual)
        self.assertEqual(score["forbidden_violations"], 1)
        self.assertEqual(score["unmapped_recall"], 1)

    def test_pipeline_expected_is_derived_by_production_functions(self) -> None:
        """管线黄金期望由生产聚合和缺口函数直接推导。"""

        by_id = {case["case_id"]: case for case in self.golden["extraction_cases"]}
        pipeline = self.golden["pipeline_case"]
        extractions = []
        for index, case_id in enumerate(pipeline["extraction_case_ids"], 1):
            case = by_id[case_id]
            exp = case["expected"]
            optional_fields = {key: exp[key] for key in ("years_experience", "education", "role_family", "seniority", "domain") if key in exp}
            optional_fields.setdefault("role_family", (exp.get("allowed_role_family") or [None])[0])
            extractions.append(JobExtraction(job_id=index, jd_hash=f"synthetic:{index}", taxonomy_version="v0",
                requirements=[MarketRequirementOutput(tag=row["tag"], type=row.get("type", row.get("type_allowed", ["must"])[0]), evidence_quote=row["evidence_quote"]) for row in exp["tags"]],
                **optional_fields))
        profile_case = next(case for case in self.golden["profile_cases"] if case["case_id"] == pipeline["profile_case_id"])
        profile_rows = [{"tag": row["tag"], "strength": row.get("strength", row.get("allowed_strengths", ["partial"])[0]), "fact_ids": row["fact_ids"]} for row in profile_case["expected"]["tags"]]
        profile = ProfileTagMap.model_validate({"profile_revision": 1, "taxonomy_version": "v0", "tags": profile_rows})
        demands = aggregate_tags(extractions, len(extractions))
        gaps = gap_matrix(demands, profile)
        expected = {"top_tags": [row.tag for row in demands[:10]], "p0": [row.tag for row in gaps if row.priority == "P0"], "p1": [row.tag for row in gaps if row.priority == "P1"]}
        self.assertEqual(expected, pipeline["expected"])
        score = score_pipeline(pipeline, extractions, profile)
        self.assertEqual(score["p0"]["f1"], 1)
        self.assertEqual(score["p1"]["f1"], 1)

    def test_round_thresholds_require_hard_checks_and_soft_quality(self) -> None:
        """软指标达标且引用/fact_id/forbidden 硬门槛全部通过才判轮次通过。"""

        extraction_score = {"tags": {"precision": 1, "recall": 1}, "type_accuracy": 1, "optional_accuracy": 1,
            "citation_valid_rate": 1, "forbidden_violations": 0, "unmapped_precision": 1, "unmapped_recall": 1}
        profile_score = {"tags": {"precision": 1, "recall": 1}, "strength_accuracy": 1, "fact_id_valid_rate": 1}
        pipeline_score = {"p0": {"f1": 1}, "p1": {"f1": 1}}
        passed = score_round([{"score": extraction_score}], [{"score": profile_score}], pipeline_score)
        self.assertTrue(passed["passed"])
        profile_score["fact_id_valid_rate"] = 0
        failed = score_round([{"score": extraction_score}], [{"score": profile_score}], pipeline_score)
        self.assertFalse(failed["passed"])
        self.assertEqual(failed["metrics"]["fact_id_valid_rate"], 0)
        self.assertIn("fact_id_invalid:0", failed["hard_failures"])


if __name__ == "__main__":
    unittest.main()
