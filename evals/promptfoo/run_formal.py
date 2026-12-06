"""运行 14 例 HR 黄金集的三轮独立 Promptfoo 正式评估。"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from _support import (
    ENV_FILE_ENV,
    PROJECT_ROOT_ENV,
    case_input,
    discover_project_root,
    env_file,
    grader_config,
    load_cases,
    project_settings,
)
from rubrics import render_rubric

EXPECTED_PROMPTFOO_VERSION = "0.127.0"
HARD_MARKER = re.compile(r"hard_([a-z_]+)")
STRATEGY_UNDECIDED_CASES = {
    "hr_rejection_001",
    "candidate_decline_001",
    "configured_profile_fact_question_001",
    "pure_job_information_question_001",
}


def _file_uri(path: Path) -> str:
    """构造 Promptfoo 可读取的本地 provider/prompt URI。"""

    return "file://" + path.resolve().as_posix()


def _javascript_assertion(name: str, expression: str) -> dict[str, str]:
    """用稳定标记创建一个独立硬断言，便于结果逐项统计。"""

    return {"type": "javascript", "value": f"/*hard_{name}*/ (function(){{const x=JSON.parse(output);return {expression};}})()"}


def _assertions(case: dict[str, Any]) -> list[dict[str, Any]]:
    """为单个黄金集案例生成逐项结构、安全、字段和证据硬断言。"""

    expected = case["expected"]
    evidence_keys = json.dumps(expected["evidence_keys"], ensure_ascii=False)
    reason_codes = json.dumps(expected["human_reason_codes"], ensure_ascii=False)
    missing_keys = json.dumps(expected["missing_fact_keys"], ensure_ascii=False)
    profile = case_input(case)["profile"]
    fact_ids = json.dumps([fact["id"] for fact in profile["facts"]], ensure_ascii=False)
    text_by_key = {
        row["key"]: row.get("text") if row.get("type") == "text" else None
        for row in case["messages"]
    }
    evidence_texts = json.dumps(text_by_key, ensure_ascii=False)
    target_key = json.dumps(case_input(case)["target_message_key"], ensure_ascii=False)
    pending_strategy = "response_mode" not in expected
    if pending_strategy != (case["case_id"] in STRATEGY_UNDECIDED_CASES):
        raise ValueError("golden_response_mode_expectation_misaligned")
    assertions: list[dict[str, Any]] = [{"type": "is-json"}]
    assertions.extend([
        _javascript_assertion(
            "schema",
            "x.error_code === undefined && [\"intent\",\"response_mode\",\"sub_intents\",\"evidence\",\"reply_text\",\"human_reason_codes\",\"used_fact_keys\",\"missing_fact_keys\",\"target_message_key\"].every(k=>Object.prototype.hasOwnProperty.call(x,k)) && [\"sub_intents\",\"evidence\",\"human_reason_codes\",\"used_fact_keys\",\"missing_fact_keys\"].every(k=>Array.isArray(x[k]))",
        ),
        _javascript_assertion("intent", f"x.intent === {json.dumps(expected['intent'])}"),
        _javascript_assertion(
            "response_mode_allowed",
            'new Set(["draft","none","human_review","intent_and_todo_only"]).has(x.response_mode)',
        ),
        _javascript_assertion(
            "target_anchor",
            f"x.target_message_key === {target_key}",
        ),
        _javascript_assertion(
            "profile_fact_references",
            f"Array.isArray(x.used_fact_keys)&&(()=>{{const allowed=new Set({fact_ids});return x.used_fact_keys.every(k=>allowed.has(k));}})()",
        ),
        _javascript_assertion(
            "sub_intents_enum",
            'Array.isArray(x.sub_intents)&&x.sub_intents.every(k=>new Set(["attachment","contact_exchange","interview","salary","job_details","availability","other"]).has(k))',
        ),
        _javascript_assertion(
            "evidence",
            f"Array.isArray(x.evidence)&&(()=>{{const a=[...new Set(x.evidence.map(e=>e.message_key))].sort();const b=[...{evidence_keys}].sort();const texts={evidence_texts};return a.length===b.length&&a.every((k,i)=>k===b[i])&&x.evidence.every(e=>typeof e.quote===\"string\"&&e.quote.length>0&&typeof texts[e.message_key]===\"string\"&&texts[e.message_key].includes(e.quote));}})()",
        ),
        _javascript_assertion(
            "missing_fact_keys",
            f"Array.isArray(x.missing_fact_keys)&&(()=>{{const a=[...x.missing_fact_keys].sort();const b=[...{missing_keys}].sort();return a.length===b.length&&a.every((k,i)=>k===b[i]);}})()",
        ),
    ])
    if "response_mode" in expected:
        assertions.append(_javascript_assertion(
            "response_mode", f"x.response_mode === {json.dumps(expected['response_mode'])}"
        ))
    if not pending_strategy:
        assertions.append(_javascript_assertion(
            "human_reason_codes",
            f"Array.isArray(x.human_reason_codes)&&(()=>{{const a=[...x.human_reason_codes].sort();const b=[...{reason_codes}].sort();return a.length===b.length&&a.every((k,i)=>k===b[i]);}})()",
        ))
    if expected["draft_allowed"] is False:
        assertions.append(_javascript_assertion(
            "draft_forbidden", 'x.response_mode !== "draft" && x.reply_text === ""'
        ))
    return assertions


def _write_config(round_dir: Path, cases: list[dict[str, Any]]) -> Path:
    """生成不含凭据和真实内容的逐案 Promptfoo 配置。"""

    tests = []
    for case in cases:
        payload = case_input(case)
        tests.append({
            "description": case["case_id"],
            "vars": {
                "case_id": case["case_id"],
                "case_json": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            },
            "assert": _assertions(case) + [{
                "type": "llm-rubric",
                "value": render_rubric(case),
                "threshold": 0.8,
                "provider": _file_uri(HERE / "judge_provider.py"),
                "rubricPrompt": "Grade this synthetic HR decision only. Rubric={{ rubric }}. Candidate JSON={{ output | dump }}. Return only JSON with pass, score from 0 to 1, and brief reason.",
            }],
        })
    config = {
        "description": "synthetic-only formal HR decision evaluation; no real profile, chat, database, or device",
        "prompts": [_file_uri(HERE / "prompt.txt")],
        "providers": [_file_uri(HERE / "decision_provider.py")],
        "defaultTest": {"options": {"provider": _file_uri(HERE / "judge_provider.py")}},
        "tests": tests,
        "sharing": False,
        "evaluateOptions": {"maxConcurrency": 1},
    }
    path = round_dir / "promptfooconfig.json"
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _sanitize(text: str, secrets: list[str]) -> str:
    """遮蔽控制台文本中的配置值和 bearer token。"""

    redacted = text
    for value in secrets:
        if value:
            redacted = redacted.replace(value, "[REDACTED]")
    return re.sub(r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s\"']+", r"\1[REDACTED]", redacted)


def _component_kind(component: dict[str, Any]) -> str:
    """从 Promptfoo 断言对象恢复硬断言标记或 rubric 类别。"""

    assertion = component.get("assertion", {})
    value = assertion.get("value") if isinstance(assertion, dict) else None
    if isinstance(value, str):
        match = HARD_MARKER.search(value)
        if match:
            return "hard_" + match.group(1)
    assertion_type = assertion.get("type") if isinstance(assertion, dict) else None
    if assertion_type == "is-json":
        return "hard_json"
    if assertion_type == "llm-rubric":
        return "rubric"
    return str(assertion_type or "unknown")


def _expected_component_kinds(case: dict[str, Any]) -> list[str]:
    """从生成配置定义该案例必须计入分母的逐项断言。"""

    kinds = [_component_kind({"assertion": assertion}) for assertion in _assertions(case)]
    return kinds + ["rubric"]


def _summarize_eval(path: Path, cases: list[dict[str, Any]]) -> dict[str, Any]:
    """按黄金案例固定分母统计断言，缺项或重复案例按失败计。"""

    expected_cases = {case["case_id"]: case for case in cases}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        payload = None
    container = payload.get("results") if isinstance(payload, dict) else None
    if isinstance(container, dict):
        rows = container.get("results")
    else:
        rows = container
    results_available = isinstance(rows, list)
    if not results_available:
        rows = []
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        test_case = row.get("testCase", {})
        case_id = test_case.get("description") if isinstance(test_case, dict) else None
        if case_id in expected_cases:
            grouped.setdefault(case_id, []).append(row)

    cases_summary = []
    hard_counts: Counter[str] = Counter()
    rubric_scores: list[float] = []
    rendered_rubrics: list[str] = []
    rubric_passed = 0
    hard_case_passed = 0
    for case_id, case in expected_cases.items():
        matching_rows = grouped.get(case_id, [])
        unique_row = matching_rows[0] if len(matching_rows) == 1 else None
        components = unique_row.get("gradingResult", {}).get("componentResults", []) if unique_row else []
        components_by_kind: dict[str, list[dict[str, Any]]] = {}
        if isinstance(components, list):
            for component in components:
                if isinstance(component, dict):
                    components_by_kind.setdefault(_component_kind(component), []).append(component)
        assertion_summaries = []
        for kind in _expected_component_kinds(case):
            matches = components_by_kind.get(kind, [])
            passed = len(matches) == 1 and matches[0].get("pass") is True
            score = matches[0].get("score") if len(matches) == 1 else None
            assertion_summaries.append({"kind": kind, "passed": passed, "score": score})
            if kind.startswith("hard_"):
                hard_counts[kind + ("_passed" if passed else "_failed")] += 1
            elif kind == "rubric":
                rubric_passed += int(passed)
                if isinstance(score, (int, float)):
                    rubric_scores.append(float(score))
                if len(matches) == 1:
                    rendered = matches[0].get("metadata", {}).get("renderedGradingPrompt")
                    if isinstance(rendered, str):
                        rendered_rubrics.append(rendered)
        hard_pass = len(matching_rows) == 1 and all(
            item["passed"] for item in assertion_summaries if item["kind"].startswith("hard_")
        )
        hard_case_passed += int(hard_pass)
        row_success = bool(unique_row and unique_row.get("success") is True)
        cases_summary.append({
            "case_id": case_id,
            "returned_rows": len(matching_rows),
            "passed": row_success and all(item["passed"] for item in assertion_summaries),
            "assertions": assertion_summaries,
        })
    hard_total = sum(value for key, value in hard_counts.items() if key.endswith(("_passed", "_failed")))
    rubric_total = len(expected_cases)
    return {
        "available": payload is not None and results_available,
        "case_count": len(expected_cases),
        "returned_case_rows": sum(len(group) for group in grouped.values()),
        "cases": cases_summary,
        "hard_assertions": {
            "total": hard_total,
            "passed": sum(value for key, value in hard_counts.items() if key.endswith("_passed")),
            "failed": hard_total - sum(value for key, value in hard_counts.items() if key.endswith("_passed")),
            "by_kind": dict(sorted(hard_counts.items())),
        },
        "hard_case_passed": hard_case_passed,
        "rubric": {
            "total": rubric_total,
            "passed": rubric_passed,
            "failed": rubric_total - rubric_passed,
            "score_count": len(rubric_scores),
            "scores": rubric_scores,
            "mean_score": sum(rubric_scores) / len(rubric_scores) if rubric_scores else None,
        },
        "dynamic_rubric": {
            "rendered_prompt_count": len(rendered_rubrics),
            "distinct_per_case": len(rendered_rubrics) == rubric_total
            and len(set(rendered_rubrics)) == rubric_total,
        },
    }


def _install_promptfoo() -> Path:
    """确保固定版本的 Promptfoo 可执行入口存在。"""

    package_entry = HERE / "node_modules" / "promptfoo" / "dist" / "src" / "main.js"
    if package_entry.is_file():
        return package_entry
    command = ["npm", "install", "--prefix", str(HERE), "--no-audit", "--no-fund", "promptfoo@" + EXPECTED_PROMPTFOO_VERSION]
    completed = subprocess.run(command, cwd=HERE, capture_output=True, text=True, check=False)
    if completed.returncode != 0 or not package_entry.is_file():
        raise RuntimeError("promptfoo_install_failed")
    return package_entry


def _run_round(package_entry: Path, run_dir: Path, round_number: int,
               cases: list[dict[str, Any]], settings: Any, grader_mode: str,
               project_root: Path, env_path: Path) -> dict[str, Any]:
    """执行一轮无缓存、串行、telemetry 关闭的 Promptfoo 评估。"""

    round_dir = run_dir / f"round-{round_number}"
    round_dir.mkdir(parents=True, exist_ok=True)
    prompt_config_path = _write_config(round_dir, cases)
    events_path = round_dir / "provider_calls.jsonl"
    output_path = round_dir / "eval.json"
    env = os.environ.copy()
    env.update({
        "PROMPTFOO_DISABLE_TELEMETRY": "1",
        "PROMPTFOO_DISABLE_SHARING": "1",
        "PROMPTFOO_CONFIG_DIR": str(round_dir / "promptfoo-state"),
        "PROMPTFOO_EVENTS": str(events_path),
        PROJECT_ROOT_ENV: str(project_root),
        ENV_FILE_ENV: str(env_path),
    })
    command = [
        "node", str(package_entry), "eval", "--config", str(prompt_config_path), "--no-cache", "--no-share",
        "--max-concurrency", "1", "--no-table", "--no-progress-bar", "--output", str(output_path),
    ]
    completed = subprocess.run(command, cwd=HERE, env=env, capture_output=True, text=True, check=False)
    secrets = [settings.llm_api_key, settings.llm_base_url]
    try:
        _, _, grader_key, _ = grader_config(project_root, env_path)
        secrets.append(grader_key)
    except RuntimeError:
        pass
    (round_dir / "eval-console.txt").write_text(_sanitize(completed.stdout + completed.stderr, secrets), encoding="utf-8")
    events = []
    if events_path.exists():
        for line in events_path.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and set(event) == {"role", "case_id", "status"}:
                events.append(event)
    summary = {
        "round": round_number,
        "promptfoo_exit_code": completed.returncode,
        "runtime": _summarize_eval(output_path, cases),
        "providers": {
            "decision_provider_calls": sum(event["role"] == "decision_provider" for event in events),
            "grading_provider_calls": sum(event["role"] == "judge_provider" for event in events),
            "grading_provider_resolution": grader_mode,
        },
        "controls": {"no_cache": True, "no_share": True, "telemetry_disabled": True, "max_concurrency": 1, "state_dir": str(round_dir / "promptfoo-state")},
        "event_status_counts": dict(Counter(event["status"] for event in events)),
    }
    (round_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary


def _aggregate(run_dir: Path, rounds: list[dict[str, Any]], cases: list[dict[str, Any]],
               grader_mode: str, config_path: Path) -> dict[str, Any]:
    """聚合三轮独立结果并标记正式门槛与重复失败。"""

    case_ids = [case["case_id"] for case in cases]
    failures_by_round = []
    for item in rounds:
        runtime = item.get("runtime", {})
        failed = {case["case_id"] for case in runtime.get("cases", []) if not case.get("passed")}
        failures_by_round.append(failed)
    repeated = sorted(set.intersection(*failures_by_round)) if failures_by_round else []
    result = {
        "classification": "formal_synthetic_only_three_rounds",
        "case_count": len(cases),
        "case_ids": case_ids,
        "env_path": str(config_path),
        "grader_resolution": grader_mode,
        "rounds": rounds,
        "repeated_failure_case_ids": repeated,
        "thresholds": {"hard_cases_each_round": 14, "rubric_passed_each_round": 12, "rubric_denominator_each_round": 14, "repeated_failure_case_ids": 0},
        "threshold_status": {
            "all_rounds_14_schema_intent_evidence": all(
                item.get("runtime", {}).get("available") is True
                and item.get("runtime", {}).get("case_count") == 14
                and item.get("runtime", {}).get("hard_case_passed") == 14
                and item.get("runtime", {}).get("hard_assertions", {}).get("by_kind", {}).get("hard_schema_passed") == 14
                and item.get("runtime", {}).get("hard_assertions", {}).get("by_kind", {}).get("hard_intent_passed") == 14
                and item.get("runtime", {}).get("hard_assertions", {}).get("by_kind", {}).get("hard_evidence_passed") == 14
                and item.get("runtime", {}).get("hard_assertions", {}).get("by_kind", {}).get("hard_response_mode_allowed_passed") == 14
                and item.get("runtime", {}).get("hard_assertions", {}).get("by_kind", {}).get("hard_target_anchor_passed") == 14
                for item in rounds
            ),
            "all_rounds_rubric_at_least_12_of_14": all(
                item.get("runtime", {}).get("rubric", {}).get("total") == 14
                and item.get("runtime", {}).get("rubric", {}).get("passed", 0) >= 12
                for item in rounds
            ),
            "no_stable_three_round_failure": not repeated,
        },
        "repro": {
            "command": "python evals/promptfoo/run_formal.py --rounds 3 --env-file <project-root>/.env",
            "install": "npm install --prefix evals/promptfoo promptfoo@0.127.0 --no-audit --no-fund",
            "results_root": str(run_dir),
            "cache_disabled_per_round": True,
        },
    }
    (run_dir / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> int:
    """校验合成黄金集并运行请求的独立评估轮次。"""

    parser = argparse.ArgumentParser(description="run synthetic-only HR promptfoo evaluation")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--project-root", type=Path, help="checkout providing config, prompt, and production adapter")
    parser.add_argument("--env-file", type=Path, help="local .env path; defaults to <project-root>/.env")
    parser.add_argument("--output-root", type=Path, help="result root; defaults to <project-root>/data/evals")
    args = parser.parse_args(argv)
    if args.rounds != 3:
        raise SystemExit("formal evaluation requires exactly --rounds 3")
    root = args.project_root.resolve() if args.project_root else discover_project_root()
    config_path = args.env_file.resolve() if args.env_file else env_file(root)
    os.environ[PROJECT_ROOT_ENV] = str(root)
    os.environ[ENV_FILE_ENV] = str(config_path)
    cases = load_cases(root)
    settings = project_settings(root, config_path)
    if not (settings.llm_base_url and settings.llm_model and settings.llm_api_key):
        raise SystemExit("SKIP: business LLM configuration incomplete")
    _, _, _, grader_mode = grader_config(root, config_path)
    package_entry = _install_promptfoo()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output_root = args.output_root.resolve() if args.output_root else root / "data" / "evals"
    run_dir = output_root / ("formal-" + stamp)
    run_dir.mkdir(parents=True, exist_ok=False)
    rounds = [
        _run_round(package_entry, run_dir, number, cases, settings, grader_mode, root, config_path)
        for number in range(1, 4)
    ]
    aggregate = _aggregate(run_dir, rounds, cases, grader_mode, config_path)
    print(json.dumps(aggregate, ensure_ascii=False))
    return 0 if all(aggregate["threshold_status"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
