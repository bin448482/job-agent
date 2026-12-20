"""使用项目配置运行 Job Supervisor 市场黄金集的真实 LLM 评测。"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DEFAULT_ROOT = HERE.parents[1]
sys.path.insert(0, str(DEFAULT_ROOT))
TRANSIENT_LLM_ERRORS = {"llm_timeout", "llm_http_error", "llm_transport_error"}

from config.settings import load_settings  # noqa: E402
from evals.market.scoring import score_extraction, score_pipeline, score_profile, score_round  # noqa: E402
from llm.market_extract import JobExtraction, ProfileTagMap, extract_job_requirements, map_profile_tags  # noqa: E402
from llm.resume_data import ResumeEntry  # noqa: E402
from market.taxonomy import Taxonomy  # noqa: E402


def _read_golden(root: Path) -> dict[str, Any]:
    """从指定项目根目录读取已提交的合成黄金集。"""

    return json.loads((root / "tests" / "testdata" / "market_golden.json").read_text(encoding="utf-8"))


def _call_with_retry(function, *, stage: str) -> tuple[Any, str | None, bool]:
    """对瞬时 LLM 错误最多重试一次，并区分基础设施与语义错误。"""

    last = None
    for attempt in range(2):
        result = function()
        code = result.error_code
        if code is None:
            return result, None, False
        last = code
        if not code.startswith("llm_"):
            return result, code, False
        if code not in TRANSIENT_LLM_ERRORS or attempt == 1:
            return result, code, True
    return result, last or f"{stage}_unknown", True


def _write_json(path: Path, value: Any) -> None:
    """以 UTF-8 写入稳定格式 JSON 评测产物。"""

    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def run(root: Path, env_file: Path, rounds: int, diagnose: bool) -> tuple[dict[str, Any], int]:
    """运行指定轮数并写入仅含指标的本机忽略目录产物。"""

    golden = _read_golden(root)
    settings = load_settings(env_file)
    taxonomy = Taxonomy.load(root / "llm" / "skill_taxonomy.json")
    run_root = root / "data" / "evals" / "market" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_root.mkdir(parents=True, exist_ok=False)
    summaries, infrastructure_errors = [], []
    for round_number in range(1, rounds + 1):
        extraction_rows, profile_rows = [], []
        extraction_models: list[JobExtraction] = []
        profile_models: dict[str, ProfileTagMap] = {}
        diagnostic_rows = []
        errors = []
        for index, case in enumerate(golden["extraction_cases"], 1):
            expected = case["expected"]

            def extract() -> Any:
                """按当前黄金案例提取职位要求，供瞬时错误重试。"""

                return extract_job_requirements(settings, index, case["jd_text"], taxonomy)

            result, error, infrastructure = _call_with_retry(extract, stage="market_extract")
            if error:
                errors.append({"case_id": case["case_id"], "stage": "extraction", "error_code": error, "infrastructure": infrastructure})
            extraction = result.extraction
            if extraction is not None:
                extraction_models.append(extraction)
                score = score_extraction(case, extraction)
            else:
                score = score_extraction(case, {"requirements": [], "unmapped": []})
            score["schema_valid"] = extraction is not None
            extraction_rows.append({"case_id": case["case_id"], "score": score})
            if diagnose:
                diagnostic_rows.append({"case_id": case["case_id"], "input": {"title": case["title"], "jd_text": case["jd_text"]}, "expected": expected, "output": extraction.model_dump() if extraction else None, "error_code": error})
        for case in golden["profile_cases"]:
            entries = [ResumeEntry.model_validate(item) for item in case["entries"]]

            def map_profile() -> Any:
                """按当前合成画像映射标签，供瞬时错误重试。"""

                return map_profile_tags(settings, 1, entries, taxonomy)

            result, error, infrastructure = _call_with_retry(map_profile, stage="profile_tag_map")
            if error:
                errors.append({"case_id": case["case_id"], "stage": "profile", "error_code": error, "infrastructure": infrastructure})
            mapping = result.mapping
            if mapping is not None:
                profile_models[case["case_id"]] = mapping
                score = score_profile(case, mapping)
            else:
                score = score_profile(case, {"tags": []})
            score["schema_valid"] = mapping is not None
            profile_rows.append({"case_id": case["case_id"], "score": score})
            if diagnose:
                diagnostic_rows.append({"case_id": case["case_id"], "input": {"entries": case["entries"]}, "expected": case["expected"], "output": mapping.model_dump() if mapping else None, "error_code": error})
        selected_profile = profile_models.get(
            golden["pipeline_case"]["profile_case_id"],
            ProfileTagMap(profile_revision=1, taxonomy_version=taxonomy.version, tags=[]),
        )
        pipeline_score = score_pipeline(golden["pipeline_case"], extraction_models, selected_profile)
        scored = score_round(extraction_rows, profile_rows, pipeline_score)
        case_results = []
        for row in extraction_rows:
            score = row["score"]
            passed = score.get("schema_valid", True) and score["tags"]["precision"] >= .80 and score["tags"]["recall"] >= .80 and score["type_accuracy"] >= .85 and score["optional_accuracy"] >= .80 and score["citation_valid_rate"] == 1 and score["forbidden_violations"] == 0 and score["unmapped_precision"] >= .70 and score["unmapped_recall"] >= .70
            case_results.append({"case_id": row["case_id"], "kind": "extraction", "passed": bool(passed), "metrics": score})
        for row in profile_rows:
            score = row["score"]
            passed = score.get("schema_valid", True) and score["tags"]["precision"] >= .80 and score["tags"]["recall"] >= .80 and score["strength_accuracy"] >= .80 and score["fact_id_valid_rate"] == 1
            case_results.append({"case_id": row["case_id"], "kind": "profile", "passed": bool(passed), "metrics": score})
        case_results.append({"case_id": "pipeline", "kind": "pipeline", "passed": pipeline_score["p0"]["f1"] >= .80 and pipeline_score["p1"]["f1"] >= .80, "metrics": pipeline_score})
        round_summary = {"round": round_number, "passed": scored["passed"], "metrics": scored["metrics"], "hard_failures": scored["hard_failures"],
                         "soft_checks_passed": scored["soft_checks_passed"], "soft_checks_total": scored["soft_checks_total"], "case_results": case_results, "errors": errors}
        round_dir = run_root / f"round-{round_number}"
        round_dir.mkdir()
        _write_json(round_dir / "summary.json", round_summary)
        if diagnose:
            _write_json(round_dir / "diagnostics.json", diagnostic_rows)
        summaries.append(round_summary)
        infrastructure_errors.extend(err for err in errors if err["infrastructure"])
    passed_rounds = sum(row["passed"] for row in summaries)
    status = "infrastructure_error" if infrastructure_errors else "passed" if passed_rounds >= 2 else "failed"
    summary = {"dataset_version": golden["dataset_version"], "rounds": rounds, "passed_rounds": passed_rounds, "status": status,
               "infrastructure_error_codes": sorted({row["error_code"] for row in infrastructure_errors}),
               "round_summaries": summaries}
    _write_json(run_root / "summary.json", summary)
    markdown = ["# Job Supervisor 市场评测", "", f"- 数据集：`{golden['dataset_version']}`", f"- 状态：`{status}`", f"- 通过轮数：{passed_rounds}/{rounds}", "", "| 轮次 | 状态 | 抽取 recall | 画像 recall | P0 F1 | P1 F1 |", "|---:|---|---:|---:|---:|---:|"]
    for row in summaries:
        metric = row["metrics"]
        markdown.append(f"| {row['round']} | {'通过' if row['passed'] else '失败'} | {metric['extraction_recall']:.3f} | {metric['profile_recall']:.3f} | {metric['p0_f1']:.3f} | {metric['p1_f1']:.3f} |")
    (run_root / "summary.md").write_text("\n".join(markdown) + "\n", encoding="utf-8")
    return {"status": status, "result_dir": str(run_root), "passed_rounds": passed_rounds}, {"passed": 0, "failed": 1, "infrastructure_error": 2}[status]


def main(argv: list[str] | None = None) -> int:
    """解析路径与轮数参数，运行评测并仅输出脱敏状态。"""

    parser = argparse.ArgumentParser(description="Run Job Supervisor market evaluation against synthetic cases")
    parser.add_argument("--project-root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--diagnose", action="store_true")
    args = parser.parse_args(argv)
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    root = args.project_root.resolve()
    env_file = args.env_file.resolve() if args.env_file else root / ".env"
    result, code = run(root, env_file, args.rounds, args.diagnose)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
