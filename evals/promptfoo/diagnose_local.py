"""运行不作为发布门槛的本地 HR 诊断评估。"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from _support import (  # noqa: E402
    ENV_FILE_ENV,
    PROJECT_ROOT_ENV,
    build_profile,
    build_view,
    case_input,
    discover_project_root,
    env_file,
    grader_config,
    load_cases,
    project_settings,
    sanitize_console,
)

PROMPTFOO_VERSION = "0.127.0"


def load_diagnostic_cases(path: Path) -> list[dict[str, Any]]:
    """读取本地预生成的案例 JSON，不查询数据库或设备。"""

    payload = json.loads(path.read_text(encoding="utf-8"))
    cases = payload.get("cases") if isinstance(payload, dict) else None
    if not isinstance(cases, list) or not cases:
        raise ValueError("diagnostic_cases_missing")
    ids = []
    for case in cases:
        if not isinstance(case, dict) or not isinstance(case.get("case_id"), str):
            raise ValueError("diagnostic_case_invalid")
        if not isinstance(case.get("messages"), list) or not case["messages"]:
            raise ValueError("diagnostic_case_messages_missing")
        # Reuse the production input projection/anchor selection before writing config.
        projected = case_input(case)
        build_profile(projected)
        build_view(projected)
        ids.append(projected["case_id"])
    if len(ids) != len(set(ids)):
        raise ValueError("diagnostic_case_id_duplicate")
    return cases


def write_diagnostic_config(round_dir: Path, cases: list[dict[str, Any]]) -> Path:
    """写入无硬断言、无裁判的本地诊断 Promptfoo 配置。"""

    tests = []
    for case in cases:
        payload = case_input(case)
        tests.append({
            "description": case["case_id"],
            "vars": {
                "case_id": case["case_id"],
                "case_json": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            },
        })
    config = {
        "description": "local HR diagnostics; not a synthetic release gate",
        "prompts": ["file://" + (HERE / "prompt.txt").resolve().as_posix()],
        "providers": ["file://" + (HERE / "decision_provider.py").resolve().as_posix()],
        "tests": tests,
        "sharing": False,
        "evaluateOptions": {"maxConcurrency": 1},
    }
    path = round_dir / "promptfooconfig.json"
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _install_promptfoo() -> Path:
    """复用仓库固定版本的本地 Promptfoo 安装。"""

    package_entry = HERE / "node_modules" / "promptfoo" / "dist" / "src" / "main.js"
    if package_entry.is_file():
        return package_entry
    command = [
        "npm", "install", "--prefix", str(HERE), "--no-audit", "--no-fund",
        "promptfoo@" + PROMPTFOO_VERSION,
    ]
    completed = subprocess.run(command, cwd=HERE, capture_output=True, text=True, check=False)
    if completed.returncode != 0 or not package_entry.is_file():
        raise RuntimeError("promptfoo_install_failed")
    return package_entry


def main(argv: list[str] | None = None) -> int:
    """仅在显式诊断请求下运行本地案例，不参与正式评估门槛。"""

    parser = argparse.ArgumentParser(description="run local HR diagnostics outside release thresholds")
    parser.add_argument("--include-real", action="store_true", required=True,
                        help="confirm that this local diagnostic path may handle private cases")
    parser.add_argument("--project-root", type=Path, help="checkout providing config and production adapter")
    parser.add_argument("--env-file", type=Path, help="local .env; defaults to <project-root>/.env")
    parser.add_argument("--input", type=Path,
                        help="prepared local cases JSON; defaults to data/evals/reference-qa/cases.json")
    parser.add_argument("--output-root", type=Path,
                        help="ignored local result root; defaults to data/evals/reference-qa")
    parser.add_argument("--dry-run", action="store_true", help="write config only, without model calls")
    args = parser.parse_args(argv)

    root = args.project_root.resolve() if args.project_root else discover_project_root()
    config_path = args.env_file.resolve() if args.env_file else env_file(root)
    os.environ[PROJECT_ROOT_ENV] = str(root)
    os.environ[ENV_FILE_ENV] = str(config_path)
    input_path = args.input.resolve() if args.input else root / "data" / "evals" / "reference-qa" / "cases.json"
    if not input_path.is_file():
        raise SystemExit("diagnostic_input_missing; provide a prepared local cases JSON")
    try:
        cases = load_diagnostic_cases(input_path)
    except Exception:
        # Parser/schema exceptions may include input snippets; keep diagnostics aggregate-only.
        raise SystemExit("diagnostic_input_invalid") from None
    settings = project_settings(root, config_path)
    if not args.dry_run and not (settings.llm_base_url and settings.llm_model and settings.llm_api_key):
        raise SystemExit("SKIP: business LLM configuration incomplete")

    output_root = args.output_root.resolve() if args.output_root else (
        root / "data" / "evals" / "reference-qa"
    )
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = output_root / ("diagnostic-" + stamp)
    run_dir.mkdir(parents=True, exist_ok=False)
    config_file = write_diagnostic_config(run_dir, cases)
    if args.dry_run:
        print(json.dumps({"mode": "local_diagnostic_config_only", "case_count": len(cases)}))
        return 0

    package_entry = _install_promptfoo()
    events_path = run_dir / "provider_calls.jsonl"
    output_path = run_dir / "eval.json"
    env = os.environ.copy()
    env.update({
        "PROMPTFOO_DISABLE_TELEMETRY": "1",
        "PROMPTFOO_DISABLE_SHARING": "1",
        "PROMPTFOO_CONFIG_DIR": str(run_dir / "promptfoo-state"),
        "PROMPTFOO_EVENTS": str(events_path),
    })
    command = [
        "node", str(package_entry), "eval", "--config", str(config_file), "--no-cache", "--no-share",
        "--max-concurrency", "1", "--no-table", "--no-progress-bar", "--output", str(output_path),
    ]
    completed = subprocess.run(command, cwd=HERE, env=env, capture_output=True, text=True, check=False)
    secrets = [settings.llm_api_key, settings.llm_base_url]
    try:
        _, _, grader_key, _ = grader_config(root, config_path)
        secrets.append(grader_key)
    except RuntimeError:
        pass
    (run_dir / "eval-console.txt").write_text(
        sanitize_console(completed.stdout + completed.stderr, secrets), encoding="utf-8"
    )
    print(json.dumps({
        "mode": "local_diagnostic_not_a_release_gate",
        "case_count": len(cases),
        "promptfoo_exit_code": completed.returncode,
        "result_dir": str(run_dir),
        "cache_disabled": True,
        "sharing_disabled": True,
        "telemetry_disabled": True,
    }, ensure_ascii=False))
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
