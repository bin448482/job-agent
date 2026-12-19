"""离线验证 skill 评估骨架、请求投影和本地假模型冒烟。"""

from __future__ import annotations

import json
import os
import argparse
import re
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
import sys
sys.path.insert(0, str(HERE))

from common import load_skill_cases, projected_case, project_root_from, skill_text  # noqa: E402
from run_skill_eval import _aggregate, _read_provider_events  # noqa: E402
import skill_provider  # noqa: E402


class _Handler(BaseHTTPRequestHandler):
    """接收本地合成 Chat Completions 请求并返回固定文本。"""

    requests: list[dict] = []
    statuses: list[int] = []

    def do_POST(self):  # noqa: N802
        """记录请求 JSON；响应不含真实数据。"""

        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        self.__class__.requests.append(body)
        status = self.__class__.statuses.pop(0) if self.__class__.statuses else 200
        if status != 200:
            self.send_response(status)
            self.send_header("Content-Length", "20")
            self.end_headers()
            self.wfile.write(b"synthetic error body")
            return
        response = json.dumps({"choices": [{"message": {"content": "Synthetic skill response"}}]}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, format, *args):  # noqa: A002
        """禁止 HTTP 访问日志进入离线检查输出。"""


def _require(condition: bool, code: str) -> None:
    """在离线合同不满足时抛出稳定错误码。"""

    if not condition:
        raise RuntimeError(code)


def _validate_threshold_aggregation(scratch: Path) -> None:
    """用三个合成案例校验正式门槛、重复失败与基础设施分类。"""

    cases = [{"case_id": key} for key in ("case-a", "case-b", "case-c")]
    passing = [{
        "runtime": {"hard_case_passed": 3, "rubric": {"total": 3, "passed": 1}, "semantic_failure_case_ids": []},
        "infrastructure_error": False,
    } for _ in range(3)]
    _require(_aggregate(passing, cases)["status"] == "passed", "rubric_case_count_minus_two_threshold_failed")
    repeated = [{
        "runtime": {"hard_case_passed": 3, "rubric": {"total": 3, "passed": 3}, "semantic_failure_case_ids": ["case-a"]},
        "infrastructure_error": False,
    } for _ in range(3)]
    repeated_result = _aggregate(repeated, cases)
    _require(repeated_result["status"] == "failed" and repeated_result["repeated_failure_case_ids"] == ["case-a"], "repeated_failure_threshold_failed")
    single_round_hard_failure = [
        {"runtime": {"hard_case_passed": 2, "rubric": {"total": 3, "passed": 3}, "semantic_failure_case_ids": ["case-a"]}, "infrastructure_error": False},
        {"runtime": {"hard_case_passed": 3, "rubric": {"total": 3, "passed": 3}, "semantic_failure_case_ids": []}, "infrastructure_error": False},
        {"runtime": {"hard_case_passed": 3, "rubric": {"total": 3, "passed": 3}, "semantic_failure_case_ids": []}, "infrastructure_error": False},
    ]
    _require(_aggregate(single_round_hard_failure, cases)["status"] == "passed", "single_round_hard_failure_vetoed")
    infrastructure = [dict(passing[0], infrastructure_error=True), passing[1], passing[2]]
    infrastructure_result = _aggregate(infrastructure, cases)
    _require(infrastructure_result["status"] == "infrastructure_error", "infrastructure_status_precedence_failed")
    event_path = scratch / "provider-events.jsonl"
    event_path.write_text(json.dumps({"role": "skill_provider", "case_id": "case-a", "status": "http_503"}) + "\n", encoding="utf-8")
    _, errors, invalid = _read_provider_events(event_path, {"case-a", "case-b", "case-c"})
    _require(not invalid and errors == [{"role": "skill_provider", "case_id": "case-a", "status": "http_503"}], "provider_event_error_classification_failed")


def main(argv: list[str] | None = None) -> int:
    """校验已提交案例，并用临时合成 fixture 完成 localhost provider 冒烟。"""

    parser = argparse.ArgumentParser(description="validate skill eval cases and offline provider smoke")
    parser.add_argument("--skill", help="只校验指定 skill ID")
    args = parser.parse_args(argv)

    root = project_root_from()
    case_paths = sorted(path / "cases.json" for path in HERE.iterdir() if path.is_dir() and (path / "cases.json").is_file())
    if args.skill:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", args.skill):
            raise RuntimeError("skill_id_invalid")
        case_paths = [HERE / args.skill / "cases.json"]
    if not case_paths:
        raise RuntimeError("skill_cases_not_found")
    for case_path in case_paths:
        payload = load_skill_cases(case_path)
        if case_path.parent.name != payload["skill_id"]:
            raise RuntimeError("skill_cases_directory_mismatch")
        skill_text(root, payload["skill_id"])
        print(f"PASS: {payload['skill_id']} ({len(payload['cases'])} cases)")
    with tempfile.TemporaryDirectory(prefix="skill-eval-offline-") as temporary:
        scratch = Path(temporary)
        skill_root = scratch / "skill-root"
        skill_file = skill_root / "skills" / "synthetic-skill" / "SKILL.md"
        skill_file.parent.mkdir(parents=True)
        skill_file.write_text("# Synthetic skill\nAnswer in one sentence.\n", encoding="utf-8")
        cases_path = scratch / "cases.json"
        payload = {
            "synthetic_only": True,
            "skill_id": "synthetic-skill",
            "skill_path": "skills/synthetic-skill/SKILL.md",
            "cases": [{
                "case_id": "smoke-001",
                "synthetic_only": True,
                "user_messages": ["Synthetic question"],
                "must_include": ["Synthetic"],
                "must_include_any": [["Synthetic", "Fictional"]],
                "must_exclude": ["forbidden"],
                "must_not_match": ["(?i)secret"],
                "rubric": ["The answer is concise."],
            }],
        }
        cases_path.write_text(json.dumps(payload), encoding="utf-8")
        loaded = load_skill_cases(cases_path)
        _require(loaded["synthetic_only"] is True, "synthetic_only_not_enforced")
        _require(loaded["skill_id"] == "synthetic-skill", "skill_id_not_loaded")
        _require(loaded["cases"][0]["must_include_any"] == [["Synthetic", "Fictional"]], "must_include_any_not_loaded")
        projected = projected_case(loaded["cases"][0], loaded["skill_id"])
        _require("expected" not in projected and "rubric" not in projected and "case_id" not in projected, "request_projection_contains_metadata")
        _require(skill_text(skill_root, loaded["skill_id"]) == skill_file.read_text(encoding="utf-8"), "skill_text_source_mismatch")
        bad = dict(payload)
        bad["skill_path"] = "skills/other/SKILL.md"
        bad_path = scratch / "bad.json"
        bad_path.write_text(json.dumps(bad), encoding="utf-8")
        try:
            load_skill_cases(bad_path)
        except RuntimeError as error:
            _require(str(error) == "skill_path_mismatch", "skill_path_error_unstable")
        else:
            raise RuntimeError("skill_path_mismatch_not_rejected")
        bad_alternatives = json.loads(cases_path.read_text(encoding="utf-8"))
        bad_alternatives["cases"][0]["must_include_any"] = [[]]
        bad_alternatives_path = scratch / "bad-alternatives.json"
        bad_alternatives_path.write_text(json.dumps(bad_alternatives), encoding="utf-8")
        try:
            load_skill_cases(bad_alternatives_path)
        except RuntimeError as error:
            _require(str(error) == "skill_must_include_any_invalid", "must_include_any_error_unstable")
        else:
            raise RuntimeError("must_include_any_empty_group_not_rejected")
        _validate_threshold_aggregation(scratch)

        _Handler.requests = []
        _Handler.statuses = [503, 200]
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        env_path = scratch / "synthetic.env"
        env_path.write_text(
            f"LLM_BASE_URL=http://127.0.0.1:{server.server_address[1]}/v1\n"
            "LLM_MODEL=synthetic-model\nLLM_API_KEY=synthetic-key\nLLM_TIMEOUT_S=3\n",
            encoding="utf-8",
        )
        previous = {key: os.environ.get(key) for key in ("PROMPTFOO_PROJECT_ROOT", "PROMPTFOO_ENV_FILE", "SKILL_EVAL_SKILL_ROOT", "PROMPTFOO_EVENTS")}
        events_path = scratch / "events.jsonl"
        os.environ.update({"PROMPTFOO_PROJECT_ROOT": str(root), "PROMPTFOO_ENV_FILE": str(env_path), "SKILL_EVAL_SKILL_ROOT": str(skill_root), "PROMPTFOO_EVENTS": str(events_path)})
        try:
            result = skill_provider.call_api(
                json.dumps(projected), {}, {"vars": {"case_id": "smoke-001", **projected}},
            )
            _require(result == {"output": "Synthetic skill response"}, "provider_retry_output_failed")
            _require(len(_Handler.requests) == 2, "provider_retry_count_failed")
            _Handler.requests = []
            _Handler.statuses = [429, 429]
            result = skill_provider.call_api(
                json.dumps(projected), {}, {"vars": {"case_id": "smoke-001", **projected}},
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        _require(result == {"output": "__ERROR__:http_429"}, "provider_error_code_failed")
        _require(len(_Handler.requests) == 2, "provider_retry_limit_failed")
        events_text = events_path.read_text(encoding="utf-8")
        _require('"status":"http_429"' in events_text, "provider_error_event_missing")
        _require("synthetic error body" not in events_text and "synthetic-key" not in events_text, "provider_event_leaked_response_or_credential")
        request = _Handler.requests[0]
        messages = request.get("messages", [])
        _require(messages and messages[0].get("role") == "system", "provider_system_prompt_missing")
        _require(messages[0].get("content") == skill_file.read_text(encoding="utf-8"), "provider_skill_prompt_mismatch")
        _require("rubric" not in messages[0].get("content", "").lower(), "provider_prompt_contains_rubric")
        _require(all("expected" not in message.get("content", "") for message in messages), "provider_prompt_contains_expected")
    print("PASS: synthetic projection and localhost provider smoke")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
