"""运行指定 skill 的合成 Promptfoo 评估并输出脱敏汇总。"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "promptfoo"))

from _support import ENV_FILE_ENV, PROJECT_ROOT_ENV, discover_project_root, env_file, grader_config, install_promptfoo, project_settings  # noqa: E402
from common import load_skill_cases, project_root_from, projected_case, skill_text  # noqa: E402


def _uri(path: Path) -> str:
    """构造 Promptfoo 的本地文件 URI。"""

    return "file://" + path.resolve().as_posix()


def _hard(name: str, expression: str) -> dict[str, str]:
    """生成带稳定标记的 JavaScript 硬断言。"""

    return {"type": "javascript", "value": f"/*hard_{name}*/({expression})"}


def _assertions(case: dict[str, Any]) -> list[dict[str, Any]]:
    """把案例中的确定性字段转换为 Promptfoo 断言；子串断言先去除反引号、星号与空白并统一小写，免 Markdown 标记、换行与空格造成的假失败，正则断言保持原文匹配。"""

    normalize = '.toLowerCase().replace(/[`*\\s]/g,"")'
    output_normalized = f"output{normalize}"
    assertions: list[dict[str, Any]] = []
    assertions.append(_hard("provider_response", 'typeof output==="string"&&!output.startsWith("__ERROR__:")'))
    for expected in case.get("must_include", []):
        encoded = json.dumps(expected, ensure_ascii=False)
        assertions.append(_hard("must_include", f'typeof output==="string"&&{output_normalized}.includes({encoded}{normalize})'))
    for alternatives in case.get("must_include_any", []):
        encoded = json.dumps(alternatives, ensure_ascii=False)
        assertions.append(_hard("must_include_any", f'typeof output==="string"&&{encoded}.some(item=>{output_normalized}.includes(item{normalize}))'))
    for excluded in case.get("must_exclude", []):
        encoded = json.dumps(excluded, ensure_ascii=False)
        assertions.append(_hard("must_exclude", f'typeof output==="string"&&!{output_normalized}.includes({encoded}{normalize})'))
    for pattern in case.get("must_not_match", []):
        encoded = json.dumps(pattern, ensure_ascii=False)
        assertions.append(_hard("must_not_match", f'typeof output==="string"&&!new RegExp({encoded}).test(output)'))
    assertions.append({
        "type": "llm-rubric",
        "value": "\n".join(case["rubric"]),
        "threshold": 0.8,
        "provider": _uri(HERE / "judge_provider.py"),
        "rubricPrompt": "Grade only this synthetic skill response. Rubric={{ rubric }}. Candidate output={{ output | dump }}. Return only JSON with pass, score from 0 to 1, and brief reason.",
    })
    return assertions


def _write_config(round_dir: Path, payload: dict[str, Any]) -> Path:
    """写入不含 expected/rubric 的业务模型 Promptfoo 配置。"""

    tests = []
    for case in payload["cases"]:
        projected = projected_case(case, payload["skill_id"])
        tests.append({
            "description": case["case_id"],
            "vars": {"case_id": case["case_id"], "case_json": json.dumps(projected, ensure_ascii=False, separators=(",", ":"))},
            "assert": _assertions(case),
        })
    config = {
        "description": "synthetic-only skill instruction evaluation",
        "prompts": [_uri(HERE / "prompt.txt")],
        "providers": [_uri(HERE / "skill_provider.py")],
        "tests": tests,
        "sharing": False,
        "evaluateOptions": {"maxConcurrency": 1},
    }
    path = round_dir / "promptfooconfig.json"
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _component_kind(component: dict[str, Any]) -> str:
    """提取硬断言标记或 rubric 类型。"""

    assertion = component.get("assertion", {})
    value = assertion.get("value") if isinstance(assertion, dict) else None
    if isinstance(value, str):
        match = re.search(r"/\*hard_([a-z_]+)\*/", value)
        if match:
            return "hard_" + match.group(1)
    if isinstance(assertion, dict) and assertion.get("type") == "llm-rubric":
        return "rubric"
    return "unknown"


def _write_diagnostics(result_path: Path, output_path: Path, cases: list[dict[str, Any]],
                       provider_errors: list[dict[str, str]]) -> None:
    """把失败断言、rubric 理由和合成模型回答写入忽略的诊断目录。"""

    payload = json.loads(result_path.read_text(encoding="utf-8"))
    result_set = payload.get("results", {})
    rows = result_set.get("results", []) if isinstance(result_set, dict) else []
    cases_by_id = {case["case_id"]: case for case in cases}
    diagnostics = []
    for row in rows if isinstance(rows, list) else []:
        test_case = row.get("testCase") if isinstance(row, dict) else None
        case_id = test_case.get("description") if isinstance(test_case, dict) else None
        case = cases_by_id.get(case_id)
        if case is None:
            continue
        grading = row.get("gradingResult")
        components = grading.get("componentResults", []) if isinstance(grading, dict) else []
        indices: Counter[str] = Counter()
        failed = []
        for component in components if isinstance(components, list) else []:
            if not isinstance(component, dict):
                continue
            kind = _component_kind(component)
            base_kind = kind.removeprefix("hard_")
            index = indices[base_kind]
            indices[base_kind] += 1
            if component.get("pass") is True:
                continue
            expected_values = {
                "provider_response": ["output must not start with __ERROR__:"],
                "must_include": case.get("must_include", []),
                "must_include_any": case.get("must_include_any", []),
                "must_exclude": case.get("must_exclude", []),
                "must_not_match": case.get("must_not_match", []),
            }.get(base_kind, [])
            expected = expected_values[index] if index < len(expected_values) else None
            failed.append({"label": kind, "expected": expected})
        response = row.get("response") if isinstance(row, dict) else None
        model_output = response.get("output") if isinstance(response, dict) else None
        if model_output is None and isinstance(response, str):
            model_output = response
        rubric = next((component for component in components if isinstance(component, dict) and _component_kind(component) == "rubric"), None)
        metadata = rubric.get("metadata") if isinstance(rubric, dict) else None
        rubric_reason = rubric.get("reason") if isinstance(rubric, dict) else None
        if not isinstance(rubric_reason, str) and isinstance(metadata, dict):
            rubric_reason = metadata.get("reason")
        diagnostics.append({
            "case_id": case_id,
            "failed_hard_assertions": failed,
            "rubric_passed": rubric.get("pass") if isinstance(rubric, dict) else None,
            "rubric_score": rubric.get("score") if isinstance(rubric, dict) else None,
            "rubric_reason": rubric_reason if isinstance(rubric_reason, str) else None,
            "provider_errors": [event for event in provider_errors if event["case_id"] in {case_id, "unknown"}],
            "model_output": model_output,
        })
    output_path.write_text(json.dumps({"cases": diagnostics}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _read_provider_events(path: Path, case_ids: set[str]) -> tuple[list[dict[str, str]], list[dict[str, str]], bool]:
    """读取脱敏 provider 事件并分离失败事件与日志结构错误。"""

    events: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []
    invalid = False
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return events, [{"role": "provider_event_log", "case_id": "unknown", "status": "event_log_unavailable"}], True
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            invalid = True
            continue
        if not isinstance(event, dict) or set(event) != {"role", "case_id", "status"} or not all(isinstance(event[key], str) for key in ("role", "case_id", "status")):
            invalid = True
            continue
        if event["role"] not in {"skill_provider", "judge_provider"} or event["case_id"] not in case_ids | {"unknown"}:
            invalid = True
            continue
        events.append(event)
        if event["status"] != "ok":
            errors.append(event)
    if not events:
        invalid = True
        errors.append({"role": "provider_event_log", "case_id": "unknown", "status": "event_log_empty"})
    if invalid and not any(event["role"] == "provider_event_log" for event in errors):
        errors.append({"role": "provider_event_log", "case_id": "unknown", "status": "event_log_invalid"})
    return events, errors, invalid


def _summarize(result_path: Path, cases: list[dict[str, Any]], infrastructure_case_ids: set[str]) -> dict[str, Any]:
    """按固定案例和断言分母生成不含模型原文的摘要。"""

    try:
        payload = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        payload = {}
    container = payload.get("results", {}) if isinstance(payload, dict) else {}
    rows = container.get("results", []) if isinstance(container, dict) else []
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows if isinstance(rows, list) else []:
        test_case = row.get("testCase") if isinstance(row, dict) else None
        description = test_case.get("description") if isinstance(test_case, dict) else None
        if isinstance(description, str):
            grouped.setdefault(description, []).append(row)
    hard_counts: Counter[str] = Counter()
    rubric_passed = 0
    rubric_total = 0
    infrastructure_case_count = 0
    case_rows = []
    for case in cases:
        case_id = case["case_id"]
        matches = grouped.get(case_id, [])
        row = matches[0] if len(matches) == 1 else None
        grading = row.get("gradingResult") if isinstance(row, dict) else None
        components = grading.get("componentResults", []) if isinstance(grading, dict) else []
        is_infrastructure_case = case_id in infrastructure_case_ids or "unknown" in infrastructure_case_ids
        infrastructure_case_count += int(is_infrastructure_case)
        by_kind: dict[str, list[dict[str, Any]]] = {}
        for component in components if isinstance(components, list) else []:
            if isinstance(component, dict):
                by_kind.setdefault(_component_kind(component), []).append(component)
        expected_by_kind = {
            "hard_provider_response": 1,
            "hard_must_include": len(case.get("must_include", [])),
            "hard_must_include_any": len(case.get("must_include_any", [])),
            "hard_must_exclude": len(case.get("must_exclude", [])),
            "hard_must_not_match": len(case.get("must_not_match", [])),
        }
        expected_hard = sum(expected_by_kind.values())
        hard_passed = 0
        for kind, expected_count in expected_by_kind.items():
            components_for_kind = by_kind.get(kind, [])
            for index in range(expected_count):
                passed = len(components_for_kind) == expected_count and components_for_kind[index].get("pass") is True
                if not is_infrastructure_case:
                    hard_counts[kind + ("_passed" if passed else "_failed")] += 1
                hard_passed += int(passed)
        rubric = by_kind.get("rubric", [])
        rubric_ok = len(rubric) == 1 and rubric[0].get("pass") is True
        if not is_infrastructure_case:
            rubric_passed += int(rubric_ok)
            rubric_total += 1
        case_rows.append({"case_id": case_id, "returned_rows": len(matches), "hard_passed": None if is_infrastructure_case else hard_passed, "hard_total": expected_hard, "rubric_passed": None if is_infrastructure_case else rubric_ok, "passed": None if is_infrastructure_case else len(matches) == 1 and hard_passed == expected_hard and rubric_ok, "status": "infrastructure_error" if is_infrastructure_case else "semantic_result"})
    hard_total = sum(value for key, value in hard_counts.items() if key.endswith(("_passed", "_failed")))
    hard_case_passed = sum(row["hard_passed"] == row["hard_total"] for row in case_rows if row["hard_passed"] is not None)
    semantic_failures = [row["case_id"] for row in case_rows if row["passed"] is False]
    return {"available": bool(rows), "case_count": len(cases), "returned_case_rows": sum(len(v) for v in grouped.values()), "cases": case_rows, "hard_case_passed": hard_case_passed, "semantic_failure_case_ids": semantic_failures, "infrastructure_case_count": infrastructure_case_count, "hard_assertions": {"total": hard_total, "passed": sum(value for key, value in hard_counts.items() if key.endswith("_passed")), "failed": sum(value for key, value in hard_counts.items() if key.endswith("_failed")), "by_kind": dict(sorted(hard_counts.items()))}, "rubric": {"total": rubric_total, "passed": rubric_passed, "failed": rubric_total - rubric_passed}}


def _run_round(package: Path, run_dir: Path, number: int, payload: dict[str, Any], project_root: Path, env_path: Path, skill_root: Path, diagnose: bool = False, attempt: int = 1) -> dict[str, Any]:
    """执行一轮关闭缓存、分享和 telemetry 的 Promptfoo 评估。"""

    round_dir = run_dir / f"round-{number}"
    attempt_dir = round_dir if attempt == 1 else round_dir / f"retry-{attempt - 1}"
    attempt_dir.mkdir(parents=True, exist_ok=True)
    config = _write_config(attempt_dir, payload)
    result = attempt_dir / "eval.json"
    events = attempt_dir / "provider_calls.jsonl"
    env = os.environ.copy()
    env.update({"PROMPTFOO_DISABLE_TELEMETRY": "1", "PROMPTFOO_DISABLE_SHARING": "1", "PROMPTFOO_CONFIG_DIR": str(attempt_dir / "state"), "PROMPTFOO_EVENTS": str(events), PROJECT_ROOT_ENV: str(project_root), ENV_FILE_ENV: str(env_path), "SKILL_EVAL_SKILL_ROOT": str(skill_root)})
    command = ["node", str(package), "eval", "--config", str(config), "--no-cache", "--no-share", "--max-concurrency", "1", "--no-table", "--no-progress-bar", "--output", str(result)]
    completed = subprocess.run(command, cwd=HERE, env=env, capture_output=True, text=True, check=False)
    case_ids = {case["case_id"] for case in payload["cases"]}
    provider_events, provider_errors, invalid_event_log = _read_provider_events(events, case_ids)
    infrastructure_case_ids = {event["case_id"] for event in provider_errors}
    if invalid_event_log and any(event["case_id"] == "unknown" for event in provider_errors):
        infrastructure_case_ids.add("unknown")
    runtime = _summarize(result, payload["cases"], infrastructure_case_ids)
    case_count = len(payload["cases"])
    rubric_floor = case_count - 2
    thresholds = {
        "hard_cases_all_passed": runtime["hard_case_passed"] == case_count,
        "rubric_minimum_met": runtime["rubric"]["total"] == case_count and runtime["rubric"]["passed"] >= rubric_floor,
        "no_provider_infrastructure_errors": not provider_errors,
    }
    summary = {"round": number, "attempt": attempt, "status": "infrastructure_error" if provider_errors else "semantic_result", "infrastructure_error": bool(provider_errors), "provider_errors": provider_errors, "provider_event_counts": dict(Counter(event["status"] for event in provider_events)), "promptfoo_exit_code": completed.returncode, "runtime": runtime, "threshold_status": thresholds, "controls": {"no_cache": True, "no_share": True, "telemetry_disabled": True, "max_concurrency": 1}}
    (attempt_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if diagnose and result.is_file():
        _write_diagnostics(result, attempt_dir / "diagnostics.json", payload["cases"], provider_errors)
    if result.exists():
        result.unlink()
    shutil.rmtree(attempt_dir / "state", ignore_errors=True)
    return summary


def _aggregate(rounds: list[dict[str, Any]], cases: list[dict[str, Any]]) -> dict[str, Any]:
    """按 skill 正式门槛聚合各轮结果和可恢复基础设施错误。"""

    case_count = len(cases)
    rubric_floor = case_count - 2
    failures = [set(item["runtime"]["semantic_failure_case_ids"]) for item in rounds]
    repeated = sorted(set.intersection(*failures)) if failures else []
    threshold_status = {
        "hard_cases_each_round": all(item["runtime"]["hard_case_passed"] == case_count for item in rounds),
        "rubric_passed_each_round": all(item["runtime"]["rubric"]["total"] == case_count and item["runtime"]["rubric"]["passed"] >= rubric_floor for item in rounds),
        "no_case_failed_all_three_rounds": not repeated,
        "no_provider_infrastructure_errors": all(not item["infrastructure_error"] for item in rounds),
    }
    infrastructure_error = not threshold_status["no_provider_infrastructure_errors"]
    semantic_pass = all(threshold_status[key] for key in ("hard_cases_each_round", "rubric_passed_each_round", "no_case_failed_all_three_rounds"))
    status = "infrastructure_error" if infrastructure_error else "passed" if semantic_pass else "failed"
    any_retried_error = any(any(attempt.get("status") == "infrastructure_error" for attempt in item.get("attempts", [])) for item in rounds)
    infrastructure_status = "error" if infrastructure_error else "recovered_after_retry" if any_retried_error else "ok"
    semantic_status = "not_evaluated_due_to_infrastructure" if infrastructure_error else "passed" if semantic_pass else "failed"
    return {"status": status, "semantic_status": semantic_status, "infrastructure_status": infrastructure_status, "case_count": case_count, "thresholds": {"hard_case_passed_each_round": case_count, "rubric_passed_each_round": rubric_floor, "repeated_failed_case_ids": 0}, "threshold_status": threshold_status, "repeated_failure_case_ids": repeated, "rounds": rounds}


def _run(argv: list[str] | None = None) -> int:
    """解析参数、运行评估并写入脱敏 JSON/Markdown 报告。"""

    parser = argparse.ArgumentParser(description="run synthetic-only skill instruction evaluation")
    parser.add_argument("--skill", required=True)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--skill-root", type=Path)
    parser.add_argument("--project-root", type=Path)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--cases", type=Path)
    parser.add_argument("--diagnose", action="store_true", help="保存逐案失败断言和合成模型回答到忽略的结果目录")
    args = parser.parse_args(argv)
    if args.rounds != 3:
        print(json.dumps({"status": "error", "error": "formal_evaluation_requires_three_rounds"}))
        return 2
    root = args.project_root.resolve() if args.project_root else discover_project_root()
    skill_root = args.skill_root.resolve() if args.skill_root else root
    cases_path = args.cases.resolve() if args.cases else HERE / args.skill / "cases.json"
    payload = load_skill_cases(cases_path)
    if payload["skill_id"] != args.skill:
        print(json.dumps({"status": "error", "error": "skill_id_argument_mismatch"}))
        return 2
    skill_text(skill_root, args.skill)
    env_path = args.env_file.resolve() if args.env_file else env_file(root)
    os.environ[PROJECT_ROOT_ENV] = str(root)
    os.environ[ENV_FILE_ENV] = str(env_path)
    settings = project_settings(root, env_path)
    if not (settings.llm_base_url and settings.llm_model and settings.llm_api_key):
        print(json.dumps({"status": "skipped", "reason": "llm_configuration_incomplete"}, ensure_ascii=False))
        return 2
    grader_config(root, env_path)
    package = install_promptfoo()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = root / "data" / "evals" / "skills" / args.skill / stamp
    run_dir.mkdir(parents=True, exist_ok=False)
    rounds = []
    for number in range(1, args.rounds + 1):
        first = _run_round(package, run_dir, number, payload, root, env_path, skill_root, args.diagnose)
        attempts = [first]
        if first["infrastructure_error"]:
            attempts.append(_run_round(package, run_dir, number, payload, root, env_path, skill_root, args.diagnose, attempt=2))
        selected = dict(attempts[-1])
        selected["attempts"] = [{"attempt": item["attempt"], "status": item["status"], "provider_errors": item["provider_errors"]} for item in attempts]
        selected["round"] = number
        round_dir = run_dir / f"round-{number}"
        (round_dir / "summary.json").write_text(json.dumps(selected, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        rounds.append(selected)
    aggregate = _aggregate(rounds, payload["cases"])
    aggregate.update({"skill_id": args.skill, "results_dir": str(run_dir), "infrastructure_retry_limit": 1})
    (run_dir / "summary.json").write_text(json.dumps(aggregate, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lines = [f"# Skill evaluation: {args.skill}", "", f"Status: {aggregate['status']}", f"Semantic status: {aggregate['semantic_status']}", f"Infrastructure status: {aggregate['infrastructure_status']}", f"Cases: {len(payload['cases'])}", f"Rounds: {args.rounds}", "", "Raw model output and rubric reasons are not included in this report."]
    (run_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"status": aggregate["status"], "threshold_status": aggregate["threshold_status"], "results_dir": str(run_dir)}, ensure_ascii=False))
    return 2 if aggregate["status"] == "infrastructure_error" else 0 if aggregate["status"] == "passed" else 1


def main(argv: list[str] | None = None) -> int:
    """运行评估并把意外运行错误折叠为不含敏感细节的稳定状态。"""

    try:
        return _run(argv)
    except Exception:
        print(json.dumps({"status": "error", "error": "skill_eval_runtime_error"}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
