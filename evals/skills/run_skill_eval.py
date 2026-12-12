"""运行指定 skill 的合成 Promptfoo 评估并输出脱敏汇总。"""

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
    """把案例中的确定性字段转换为 Promptfoo 断言。"""

    assertions: list[dict[str, Any]] = []
    for expected in case.get("must_include", []):
        encoded = json.dumps(expected, ensure_ascii=False)
        assertions.append(_hard("must_include", f'typeof output==="string"&&output.toLowerCase().includes({encoded}.toLowerCase())'))
    for excluded in case.get("must_exclude", []):
        encoded = json.dumps(excluded, ensure_ascii=False)
        assertions.append(_hard("must_exclude", f'typeof output==="string"&&!output.toLowerCase().includes({encoded}.toLowerCase())'))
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


def _summarize(result_path: Path, cases: list[dict[str, Any]]) -> dict[str, Any]:
    """按固定案例和断言分母生成不含模型原文的摘要。"""

    try:
        payload = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        payload = {}
    container = payload.get("results", {}) if isinstance(payload, dict) else {}
    rows = container.get("results", []) if isinstance(container, dict) else []
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows if isinstance(rows, list) else []:
        description = row.get("testCase", {}).get("description") if isinstance(row, dict) else None
        if isinstance(description, str):
            grouped.setdefault(description, []).append(row)
    hard_counts: Counter[str] = Counter()
    rubric_passed = 0
    case_rows = []
    for case in cases:
        case_id = case["case_id"]
        matches = grouped.get(case_id, [])
        row = matches[0] if len(matches) == 1 else None
        components = row.get("gradingResult", {}).get("componentResults", []) if isinstance(row, dict) else []
        by_kind: dict[str, list[dict[str, Any]]] = {}
        for component in components if isinstance(components, list) else []:
            if isinstance(component, dict):
                by_kind.setdefault(_component_kind(component), []).append(component)
        expected_by_kind = {
            "hard_must_include": len(case.get("must_include", [])),
            "hard_must_exclude": len(case.get("must_exclude", [])),
            "hard_must_not_match": len(case.get("must_not_match", [])),
        }
        expected_hard = sum(expected_by_kind.values())
        hard_passed = 0
        for kind, expected_count in expected_by_kind.items():
            components_for_kind = by_kind.get(kind, [])
            for index in range(expected_count):
                passed = len(components_for_kind) == expected_count and components_for_kind[index].get("pass") is True
                hard_counts[kind + ("_passed" if passed else "_failed")] += 1
                hard_passed += int(passed)
        rubric = by_kind.get("rubric", [])
        rubric_ok = len(rubric) == 1 and rubric[0].get("pass") is True
        rubric_passed += int(rubric_ok)
        case_rows.append({"case_id": case_id, "returned_rows": len(matches), "hard_passed": hard_passed, "hard_total": expected_hard, "rubric_passed": rubric_ok, "passed": len(matches) == 1 and hard_passed == expected_hard and rubric_ok})
    hard_total = sum(value for key, value in hard_counts.items() if key.endswith(("_passed", "_failed")))
    return {"available": bool(rows), "case_count": len(cases), "returned_case_rows": sum(len(v) for v in grouped.values()), "cases": case_rows, "hard_assertions": {"total": hard_total, "passed": sum(value for key, value in hard_counts.items() if key.endswith("_passed")), "failed": sum(value for key, value in hard_counts.items() if key.endswith("_failed")), "by_kind": dict(sorted(hard_counts.items()))}, "rubric": {"total": len(cases), "passed": rubric_passed, "failed": len(cases) - rubric_passed}}


def _run_round(package: Path, run_dir: Path, number: int, payload: dict[str, Any], project_root: Path, env_path: Path, skill_root: Path) -> dict[str, Any]:
    """执行一轮关闭缓存、分享和 telemetry 的 Promptfoo 评估。"""

    round_dir = run_dir / f"round-{number}"
    round_dir.mkdir(parents=True, exist_ok=True)
    config = _write_config(round_dir, payload)
    result = round_dir / "eval.json"
    events = round_dir / "provider_calls.jsonl"
    env = os.environ.copy()
    env.update({"PROMPTFOO_DISABLE_TELEMETRY": "1", "PROMPTFOO_DISABLE_SHARING": "1", "PROMPTFOO_CONFIG_DIR": str(round_dir / "state"), "PROMPTFOO_EVENTS": str(events), PROJECT_ROOT_ENV: str(project_root), ENV_FILE_ENV: str(env_path), "SKILL_EVAL_SKILL_ROOT": str(skill_root)})
    command = ["node", str(package), "eval", "--config", str(config), "--no-cache", "--no-share", "--max-concurrency", "1", "--no-table", "--no-progress-bar", "--output", str(result)]
    completed = subprocess.run(command, cwd=HERE, env=env, capture_output=True, text=True, check=False)
    summary = {"round": number, "promptfoo_exit_code": completed.returncode, "runtime": _summarize(result, payload["cases"]), "controls": {"no_cache": True, "no_share": True, "telemetry_disabled": True, "max_concurrency": 1}}
    (round_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if result.exists():
        result.unlink()
    return summary


def _run(argv: list[str] | None = None) -> int:
    """解析参数、运行评估并写入脱敏 JSON/Markdown 报告。"""

    parser = argparse.ArgumentParser(description="run synthetic-only skill instruction evaluation")
    parser.add_argument("--skill", required=True)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--skill-root", type=Path)
    parser.add_argument("--project-root", type=Path)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--cases", type=Path)
    args = parser.parse_args(argv)
    if args.rounds <= 0:
        print(json.dumps({"status": "error", "error": "rounds_invalid"}))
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
    rounds = [_run_round(package, run_dir, number, payload, root, env_path, skill_root) for number in range(1, args.rounds + 1)]
    passed = all(item["promptfoo_exit_code"] == 0 and all(row["passed"] for row in item["runtime"]["cases"]) for item in rounds)
    aggregate = {"status": "passed" if passed else "failed", "skill_id": args.skill, "case_count": len(payload["cases"]), "rounds": rounds, "results_dir": str(run_dir)}
    (run_dir / "summary.json").write_text(json.dumps(aggregate, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lines = [f"# Skill evaluation: {args.skill}", "", f"Status: {aggregate['status']}", f"Cases: {len(payload['cases'])}", f"Rounds: {args.rounds}", "", "Raw model output is not included in this report."]
    (run_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"status": aggregate["status"], "results_dir": str(run_dir)}, ensure_ascii=False))
    return 0 if passed else 1


def main(argv: list[str] | None = None) -> int:
    """运行评估并把意外运行错误折叠为不含敏感细节的稳定状态。"""

    try:
        return _run(argv)
    except Exception:
        print(json.dumps({"status": "error", "error": "skill_eval_runtime_error"}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
