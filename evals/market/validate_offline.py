"""校验市场黄金集 schema、预期推导与 fake transport 离线通路。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from config.settings import Settings  # noqa: E402
from evals.market.scoring import score_extraction, score_pipeline, score_profile, score_round  # noqa: E402
from llm.market_extract import extract_job_requirements, map_profile_tags  # noqa: E402
from llm.resume_data import ResumeEntry  # noqa: E402
from market.aggregate import aggregate_tags, gap_matrix  # noqa: E402
from market.taxonomy import Taxonomy  # noqa: E402

GOLDEN = ROOT / "tests" / "testdata" / "market_golden.json"


def _expected_transport(expected: dict):
    """返回生产 JSON 客户端可调用的固定合成响应 transport。"""

    import json

    def transport(url: str, headers: dict, body: bytes, timeout: float):
        """封装为 OpenAI-compatible JSON 响应，供生产解析器读取。"""

        envelope = {"choices": [{"message": {"content": json.dumps(expected, ensure_ascii=False)}}]}
        return 200, json.dumps(envelope, ensure_ascii=False).encode("utf-8")

    return transport


def _require(condition: bool, code: str) -> None:
    """在离线合同失败时抛出稳定原因码。"""

    if not condition:
        raise RuntimeError(code)


def validate() -> dict:
    """验证黄金集、生产适配器 fake transport 及正负评分路径。"""

    data = json.loads(GOLDEN.read_text(encoding="utf-8"))
    _require(data.get("schema_version") == 1 and isinstance(data.get("dataset_version"), str) and data.get("synthetic_only") is True and data.get("taxonomy_version") == "v0", "golden_metadata_invalid")
    taxonomy = Taxonomy.load(ROOT / "llm" / "skill_taxonomy.json")
    _require(data.get("taxonomy_version") == taxonomy.version, "taxonomy_version_mismatch")
    known = {item.tag for item in taxonomy.tags}
    for case in data["extraction_cases"]:
        _require(case.get("synthetic_only") is True and case.get("case_id") and case.get("title") and case.get("jd_text") and isinstance(case.get("expected", {}).get("tags"), list), "extraction_case_invalid")
        _require(all(row["tag"] in known for row in case["expected"]["tags"]), "extraction_tag_unknown")
    for case in data["profile_cases"]:
        _require(case.get("synthetic_only") is True and isinstance(case.get("entries"), list) and isinstance(case.get("expected", {}).get("tags"), list), "profile_case_invalid")
        ids = {entry["id"] for entry in case["entries"]}
        _require(all(row["tag"] in known and set(row["fact_ids"]) <= ids for row in case["expected"]["tags"]), "profile_expectation_invalid")

    extraction_by_id = {case["case_id"]: case for case in data["extraction_cases"]}
    profile_by_id = {case["case_id"]: case for case in data["profile_cases"]}
    pipeline = data["pipeline_case"]
    expected_extractions = []
    for index, case_id in enumerate(pipeline["extraction_case_ids"], 1):
        case = extraction_by_id[case_id]
        result = case["expected"]
        expected_extractions.append({"job_id": index, "jd_hash": f"synthetic:{index}", "taxonomy_version": taxonomy.version,
                                     "requirements": [{"tag": row["tag"], "type": row.get("type", row.get("type_allowed", ["must"])[0]), "evidence_quote": row["evidence_quote"]} for row in result["tags"]],
                                     **{k: result.get(k) for k in ("years_experience", "education", "role_family", "seniority", "domain")},
                                     "role_family": result.get("role_family", (result.get("allowed_role_family") or [None])[0]),
                                     "unmapped": result.get("allowed_unmapped", [])})
    profile_case = profile_by_id[pipeline["profile_case_id"]]
    from llm.market_extract import JobExtraction, ProfileTagMap
    extraction_models = [JobExtraction.model_validate(item) for item in expected_extractions]
    profile_rows = [{"tag": row["tag"], "strength": row.get("strength", row.get("allowed_strengths", ["partial"])[0]), "fact_ids": row["fact_ids"]} for row in profile_case["expected"]["tags"]]
    profile_model = ProfileTagMap.model_validate({"profile_revision": 1, "taxonomy_version": taxonomy.version, "tags": profile_rows})
    demands = aggregate_tags(extraction_models, len(extraction_models))
    gaps = gap_matrix(demands, profile_model)
    derived = {"top_tags": [item.tag for item in demands[:10]], "p0": [item.tag for item in gaps if item.priority == "P0"], "p1": [item.tag for item in gaps if item.priority == "P1"]}
    _require(derived == pipeline["expected"], "pipeline_expected_not_derivable")

    extraction_scores, profile_scores = [], []
    settings = Settings(llm_base_url="http://127.0.0.1", llm_model="offline", llm_api_key="offline")
    for index, case in enumerate(data["extraction_cases"], 1):
        result_expected = case["expected"]
        expected = {"requirements": [{"tag": row["tag"], "type": row.get("type", row.get("type_allowed", ["must"])[0]), "evidence_quote": row["evidence_quote"]} for row in result_expected["tags"]],
                    **{k: result_expected.get(k) for k in ("years_experience", "education", "role_family", "seniority", "domain")},
                    "role_family": result_expected.get("role_family", (result_expected.get("allowed_role_family") or [None])[0]),
                    "unmapped": result_expected.get("allowed_unmapped", [])}
        result = extract_job_requirements(settings, index, case["jd_text"], taxonomy, transport=_expected_transport(expected))
        _require(result.error_code is None and result.extraction is not None, "fake_extraction_failed")
        score = score_extraction(case, result.extraction)
        _require(score["tags"]["f1"] == 1 and score["type_accuracy"] == 1 and score["citation_valid_rate"] == 1, "extraction_full_score_failed")
        extraction_scores.append({"score": score})
    for case in data["profile_cases"]:
        entries = [ResumeEntry.model_validate(entry) for entry in case["entries"]]
        expected = {"tags": [{"tag": row["tag"], "strength": row.get("strength", row.get("allowed_strengths", ["partial"])[0]), "fact_ids": row["fact_ids"]} for row in case["expected"]["tags"]]}
        result = map_profile_tags(settings, 1, entries, taxonomy, transport=_expected_transport(expected))
        _require(result.error_code is None and result.mapping is not None, "fake_profile_failed")
        score = score_profile(case, result.mapping)
        _require(score["tags"]["f1"] == 1 and score["fact_id_valid_rate"] == 1, "profile_full_score_failed")
        profile_scores.append({"score": score})

    pipeline_score = score_pipeline(pipeline, extraction_models, profile_model)
    round_score = score_round(extraction_scores, profile_scores, pipeline_score)
    _require(round_score["passed"], "golden_round_threshold_failed")
    # Score-level negative paths must reject missing labels, wrong type, and foreign fact IDs.
    negative_case = data["extraction_cases"][0]
    missing = score_extraction(negative_case, {"requirements": [], "unmapped": []})
    wrong_type_data = {"requirements": [dict(negative_case["expected"]["tags"][0], type="nice" if negative_case["expected"]["tags"][0]["type"] == "must" else "must", evidence_quote=negative_case["expected"]["tags"][0]["evidence_quote"])]}
    wrong_type = score_extraction(negative_case, wrong_type_data)
    _require(missing["tags"]["recall"] == 0 and wrong_type["type_accuracy"] == 0, "negative_extraction_path_failed")
    allowed_case = {"jd_text": "必须熟悉 API", "expected": {"tags": [{"tag": "backend_api", "type_allowed": ["must", "nice"], "evidence_quote": "必须熟悉 API"}],
                     "allowed_role_family": ["后端开发", "平台工程"]}}
    allowed_score = score_extraction(allowed_case, {"requirements": [{"tag": "backend_api", "type": "nice", "evidence_quote": "必须熟悉 API"}], "role_family": "平台工程"})
    rejected_role = score_extraction(allowed_case, {"requirements": [{"tag": "backend_api", "type": "nice", "evidence_quote": "必须熟悉 API"}], "role_family": "安全研发"})
    omitted_optional = score_extraction({"jd_text": "无可选预期", "expected": {"tags": []}}, {"requirements": []})
    _require(allowed_score["type_accuracy"] == 1 and allowed_score["optional_accuracy"] == 1 and rejected_role["optional_accuracy"] == 0,
             "allowed_type_or_role_scoring_failed")
    _require(omitted_optional["optional_fields"] == 0 and omitted_optional["optional_accuracy"] == 1, "omitted_optional_scoring_failed")
    _require("必须熟悉 API" not in json.dumps(allowed_score, ensure_ascii=False), "tag_diagnostic_contains_jd_text")
    allowed_strength_case = {"entries": [{"id": "f1"}], "expected": {"tags": [{"tag": "python", "strength": "partial", "allowed_strengths": ["partial", "strong"], "fact_ids": ["f1"]}]}}
    allowed_strength = score_profile(allowed_strength_case, {"tags": [{"tag": "python", "strength": "strong", "fact_ids": ["f1"]}]})
    rejected_strength = score_profile(allowed_strength_case, {"tags": [{"tag": "python", "strength": "partial", "fact_ids": ["foreign"]}]})
    _require(allowed_strength["strength_accuracy"] == 1 and rejected_strength["strength_accuracy"] == 1 and rejected_strength["fact_id_valid_rate"] == 0,
             "allowed_strength_or_fact_id_hard_gate_failed")
    bad_profile = dict(profile_case, expected={"tags": [{"tag": "backend_api", "strength": "strong", "fact_ids": ["foreign_fact"]}]})
    bad_score = score_profile(bad_profile, {"tags": [{"tag": "backend_api", "strength": "strong", "fact_ids": ["foreign_fact"]}]})
    _require(bad_score["fact_id_valid_rate"] == 0, "negative_fact_id_path_failed")
    return {"extraction_cases": len(data["extraction_cases"]), "profile_cases": len(data["profile_cases"]), "pipeline": derived, "passed": True}


def main() -> int:
    """运行不读取配置文件的本地离线验证并打印脱敏汇总。"""

    result = validate()
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
