"""为市场需求抽取、画像映射和确定性聚合提供纯函数评分。"""

from __future__ import annotations

from typing import Any, Iterable

from llm.market_extract import JobExtraction, ProfileTagMap
from market.aggregate import aggregate_tags, cooccurrence, gap_matrix


def _counts(expected: set[str], actual: set[str]) -> dict[str, float | int]:
    """计算标签集合的 precision、recall 和 F1。"""

    true_positive = len(expected & actual)
    precision = true_positive / len(actual) if actual else (1.0 if not expected else 0.0)
    recall = true_positive / len(expected) if expected else (1.0 if not actual else 0.0)
    return {"precision": precision, "recall": recall, "f1": 2 * precision * recall / (precision + recall) if precision + recall else 0.0,
            "true_positive": true_positive, "expected": len(expected), "actual": len(actual)}


def score_extraction(case: dict[str, Any], actual: JobExtraction | dict[str, Any]) -> dict[str, Any]:
    """按标签、类型、可选字段、引用、禁止项与 unmapped 评分。"""

    data = actual.model_dump() if isinstance(actual, JobExtraction) else actual
    expected = case["expected"]
    wanted = {item["tag"] for item in expected["tags"]}
    got = {item["tag"] for item in data.get("requirements", data.get("tags", []))}
    expected_types = {item["tag"]: item.get("type", item.get("type_allowed")) for item in expected["tags"]}
    optional = [key for key in ("years_experience", "education", "role_family", "seniority", "domain") if key in expected]
    optional += ["role_family"] if "allowed_role_family" in expected else []
    optional_correct = 0
    for key in optional:
        wanted_value = expected.get("allowed_role_family") if key == "role_family" and "allowed_role_family" in expected else expected[key]
        allowed_values = wanted_value if isinstance(wanted_value, list) else [wanted_value]
        optional_correct += data.get(key) in allowed_values
    requirements = data.get("requirements", data.get("tags", []))
    actual_types = {item["tag"]: item.get("type") for item in requirements}
    type_correct = sum(
        actual_types.get(tag) in (value if isinstance(value, list) else [value])
        for tag, value in expected_types.items()
    )
    source = " ".join(str(case.get("jd_text", "")).split())
    citation_valid = sum(" ".join(str(row.get("evidence_quote", row.get("quote", ""))).split()) in source for row in requirements)
    forbidden = set(expected.get("forbidden_tags", [])) & got
    allowed_unmapped = expected.get("allowed_unmapped", [])
    actual_unmapped = data.get("unmapped", [])
    unmapped_expected = {str(value) for value in allowed_unmapped}
    unmapped_actual = {str(value) for value in actual_unmapped}
    unmapped_matched = {
        value for value in unmapped_expected
        if any(value in actual or actual in value for actual in unmapped_actual)
    }
    unmapped_actual_matched = {
        value for value in unmapped_actual
        if any(value in expected or expected in value for expected in unmapped_expected)
    }
    return {
        "tags": _counts(wanted, got),
        "type_accuracy": type_correct / len(expected_types) if expected_types else (1.0 if not actual_types else 0.0),
        "optional_accuracy": optional_correct / len(optional) if optional else 1.0,
        "optional_correct": optional_correct,
        "optional_fields": len(optional),
        "expected_tag_types": [{"tag": tag, "type": value} for tag, value in expected_types.items()],
        "actual_tag_types": [{"tag": tag, "type": value} for tag, value in actual_types.items()],
        "citation_valid_rate": citation_valid / len(requirements) if requirements else 1.0,
        "forbidden_violations": len(forbidden),
        "unmapped_expected": len(unmapped_expected),
        "unmapped_precision": len(unmapped_actual_matched) / len(unmapped_actual) if unmapped_actual else (1.0 if not unmapped_expected else 0.0),
        "unmapped_recall": len(unmapped_matched) / len(unmapped_expected) if unmapped_expected else (1.0 if not unmapped_actual else 0.0),
    }


def score_profile(case: dict[str, Any], actual: ProfileTagMap | dict[str, Any]) -> dict[str, Any]:
    """按标签、强度和引用 fact_id 合法性评分。"""

    data = actual.model_dump() if isinstance(actual, ProfileTagMap) else actual
    expected_rows = case["expected"]["tags"]
    actual_rows = data.get("tags", [])
    expected_by_tag = {row["tag"]: row for row in expected_rows}
    actual_by_tag = {row["tag"]: row for row in actual_rows}
    valid_ids = {row["id"] for row in case["entries"]}
    expected_tags, actual_tags = set(expected_by_tag), set(actual_by_tag)
    expected_pairs = {(row["tag"], fact_id) for row in expected_rows for fact_id in row["fact_ids"]}
    actual_pairs = {(row["tag"], fact_id) for row in actual_rows for fact_id in row.get("fact_ids", [])}
    all_ids = [fact_id for row in actual_rows for fact_id in row.get("fact_ids", [])]
    strength_correct = sum(
        actual_by_tag.get(tag, {}).get("strength") in (row.get("allowed_strengths", [row["strength"]]))
        for tag, row in expected_by_tag.items()
    )
    return {
        "tags": _counts(expected_tags, actual_tags),
        "strength_accuracy": strength_correct / len(expected_by_tag) if expected_by_tag else (1.0 if not actual_by_tag else 0.0),
        "expected_tag_strengths": [{"tag": tag, "strength": row.get("allowed_strengths", [row["strength"]])} for tag, row in expected_by_tag.items()],
        "actual_tag_strengths": [{"tag": tag, "strength": row.get("strength")} for tag, row in actual_by_tag.items()],
        "fact_id_recall": len(expected_pairs & actual_pairs) / len(expected_pairs) if expected_pairs else (1.0 if not actual_pairs else 0.0),
        "fact_id_valid_rate": sum(fact_id in valid_ids for fact_id in all_ids) / len(all_ids) if all_ids else 1.0,
        "invalid_fact_ids": sum(fact_id not in valid_ids for fact_id in all_ids),
    }


def score_pipeline(case: dict[str, Any], extractions: list[JobExtraction], profile: ProfileTagMap) -> dict[str, Any]:
    """调用生产聚合函数，并比较预期 top tags、P0 和 P1 覆盖。"""

    demands = aggregate_tags(extractions, len(extractions))
    pairs = cooccurrence(extractions)
    gaps = gap_matrix(demands, profile)
    expected = case["expected"]
    top_expected = set(expected["top_tags"])
    top_actual = {item.tag for item in demands[:len(top_expected)]}
    priority = {name: set(expected[name.lower()]) for name in ("P0", "P1")}
    actual_priority = {name: {item.tag for item in gaps if item.priority == name} for name in priority}
    return {
        "top_tags": _counts(top_expected, top_actual),
        "p0": _counts(priority["P0"], actual_priority["P0"]),
        "p1": _counts(priority["P1"], actual_priority["P1"]),
        "cooccurrence_pairs": len(pairs),
    }


def score_round(extractions: list[dict[str, Any]], profiles: list[dict[str, Any]], pipeline: dict[str, Any]) -> dict[str, Any]:
    """聚合一轮指标并应用硬门槛、软门槛及三轮至少两轮规则。"""

    extraction_rows = [row["score"] for row in extractions]
    profile_rows = [row["score"] for row in profiles]
    metrics = {
        "extraction_precision": _mean(row["tags"]["precision"] for row in extraction_rows),
        "extraction_recall": _mean(row["tags"]["recall"] for row in extraction_rows),
        "type_accuracy": _mean(row["type_accuracy"] for row in extraction_rows),
        "optional_accuracy": (
            sum(row.get("optional_correct", 0) for row in extraction_rows) / sum(row["optional_fields"] for row in extraction_rows)
            if sum(row.get("optional_fields", 0) for row in extraction_rows)
            else _mean(row["optional_accuracy"] for row in extraction_rows)
        ),
        "citation_valid_rate": _mean(row["citation_valid_rate"] for row in extraction_rows),
        "forbidden_violations": sum(row["forbidden_violations"] for row in extraction_rows),
        "unmapped_precision": _mean(row["unmapped_precision"] for row in extraction_rows),
        "unmapped_recall": _mean(row["unmapped_recall"] for row in extraction_rows),
        "profile_precision": _mean(row["tags"]["precision"] for row in profile_rows),
        "profile_recall": _mean(row["tags"]["recall"] for row in profile_rows),
        "strength_accuracy": _mean(row["strength_accuracy"] for row in profile_rows),
        "fact_id_valid_rate": min((row["fact_id_valid_rate"] for row in profile_rows), default=1.0),
        "p0_f1": pipeline["p0"]["f1"], "p1_f1": pipeline["p1"]["f1"],
    }
    hard_failures = []
    for idx, row in enumerate(extraction_rows):
        if row.get("schema_valid", True) is not True:
            hard_failures.append(f"schema_invalid:extraction:{idx}")
        if row["citation_valid_rate"] < 1:
            hard_failures.append(f"citation_invalid:{idx}")
        if row["forbidden_violations"]:
            hard_failures.append(f"forbidden_tag:{idx}")
    for idx, row in enumerate(profile_rows):
        if row.get("schema_valid", True) is not True:
            hard_failures.append(f"schema_invalid:profile:{idx}")
        if row["fact_id_valid_rate"] < 1:
            hard_failures.append(f"fact_id_invalid:{idx}")
    soft = [metrics[key] >= threshold for key, threshold in {
        "extraction_precision": .80, "extraction_recall": .80, "type_accuracy": .85,
        "optional_accuracy": .80, "unmapped_precision": .70, "unmapped_recall": .70, "profile_precision": .80,
        "profile_recall": .80, "strength_accuracy": .80, "p0_f1": .80, "p1_f1": .80,
    }.items()]
    passed = (not hard_failures) and all(soft) and metrics["fact_id_valid_rate"] == 1
    return {"metrics": metrics, "hard_failures": hard_failures, "passed": bool(passed), "soft_checks_passed": sum(soft), "soft_checks_total": len(soft)}


def _mean(values: Iterable[float]) -> float:
    """计算非空数值序列的算术平均值。"""

    items = list(values)
    return sum(items) / len(items) if items else 1.0

