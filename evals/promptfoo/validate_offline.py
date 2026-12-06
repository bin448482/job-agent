"""验证 promptfoo runner 和本地诊断配置的合成离线正反例。"""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
os.environ.setdefault("PROMPTFOO_PROJECT_ROOT", str(HERE.parents[1]))

from _support import (  # noqa: E402
    ENV_FILE_ENV,
    PROJECT_ROOT_ENV,
    build_profile,
    build_view,
    case_input,
    discover_project_root,
    grader_config,
    load_cases,
    project_settings,
)
from diagnose_local import load_diagnostic_cases, main as diagnostic_main, write_diagnostic_config  # noqa: E402
from run_formal import (  # noqa: E402
    STRATEGY_UNDECIDED_CASES,
    _assertions,
    _component_kind,
    _summarize_eval,
    _write_config,
    _run_round,
)


def _require(condition: bool, message: str) -> None:
    """以不包含案例正文或配置值的错误信息执行离线核验。"""

    if not condition:
        raise AssertionError(message)


def _verify_config_resolution(root: Path, scratch: Path) -> None:
    """用虚构配置验证业务 loader、评分专用键和同模型回退。"""

    dedicated = scratch / "dedicated.env"
    dedicated.write_text(
        "LLM_BASE_URL=https://business.invalid/v1\n"
        "LLM_MODEL=synthetic-business\n"
        "LLM_API_KEY=synthetic-business-key\n"
        "LLM_GRADER_BASE_URL=https://grader.invalid/v1\n"
        "LLM_GRADER_MODEL=synthetic-grader\n"
        "LLM_GRADER_API_KEY=synthetic-grader-key\n",
        encoding="utf-8",
    )
    settings = project_settings(root, dedicated)
    base_url, model, _api_key, mode = grader_config(root, dedicated)
    _require(settings.llm_model == "synthetic-business", "business_config_loader_projection_failed")
    _require((base_url, model, mode) == (
        "https://grader.invalid/v1", "synthetic-grader", "dedicated LLM_GRADER_* provider"
    ), "dedicated_grader_projection_failed")

    fallback = scratch / "fallback.env"
    fallback.write_text(
        "LLM_BASE_URL=https://business.invalid/v1\n"
        "LLM_MODEL=synthetic-business\n"
        "LLM_API_KEY=synthetic-business-key\n",
        encoding="utf-8",
    )
    _base, fallback_model, _key, fallback_mode = grader_config(root, fallback)
    _require(fallback_model == "synthetic-business", "grader_model_fallback_failed")
    _require(fallback_mode == "LLM_* fallback; same model; not independent", "same_model_limit_missing")

    partial = scratch / "partial.env"
    partial.write_text(
        "LLM_BASE_URL=https://business.invalid/v1\n"
        "LLM_MODEL=synthetic-business\n"
        "LLM_API_KEY=synthetic-business-key\n"
        "LLM_GRADER_MODEL=synthetic-grader\n",
        encoding="utf-8",
    )
    try:
        grader_config(root, partial)
    except RuntimeError as error:
        _require(str(error) == "grader_config_incomplete", "partial_grader_failure_not_stable")
    else:
        raise AssertionError("partial_grader_config_accepted")


def _verify_production_projection(root: Path, cases: list[dict[str, Any]]) -> None:
    """拦截生产适配器的合成请求并核对事实、锚点、历史与披露投影。"""

    os.environ[PROJECT_ROOT_ENV] = str(root)
    os.environ.pop(ENV_FILE_ENV, None)
    from config.settings import Settings
    from llm.preflight import project_profile
    from workflows.boss.hr_decision import decide_hr_intent

    settings = Settings(
        llm_base_url="https://synthetic.invalid/v1",
        llm_model="synthetic-model",
        llm_api_key="synthetic-key-never-sent",
    )
    for case in cases:
        payload = case_input(case)
        profile = build_profile(payload)
        view = build_view(payload)
        captured: dict[str, Any] = {}

        def offline_transport(_url, _headers, body, _timeout):
            request = json.loads(body.decode("utf-8"))
            captured.update(json.loads(request["messages"][1]["content"]))
            return 503, b""

        result = decide_hr_intent(
            view,
            profile,
            settings,
            disclosure_status=payload["disclosure_status"],
            target_message_key=payload["target_message_key"],
            transport=offline_transport,
        )
        _require(not result.valid, "offline_transport_unexpected_success")
        _require(captured.get("processing_pointer") == {
            "message_key": payload["target_message_key"]
        }, "target_anchor_projection_failed")
        _require(captured.get("facts") == [fact.model_dump() for fact in project_profile(profile).facts],
                 "profile_facts_projection_failed")
        _require(captured.get("identity") == profile.identity.model_dump(), "profile_identity_projection_failed")
        _require(captured.get("profile_revision") == profile.source.revision, "profile_revision_projection_failed")
        _require(captured.get("disclosure_status") == payload["disclosure_status"],
                 "disclosure_projection_failed")
        _require(captured.get("read_scope") == payload["read_scope"], "read_scope_projection_failed")
        _require(captured.get("latest_tail_visible") == payload["latest_tail_visible"],
                 "tail_visibility_projection_failed")
        _require(captured.get("missing_or_truncated") == payload["missing_or_truncated"],
                 "history_gap_projection_failed")
        projected_messages = [
            {"key": row["key"], "direction": row["direction"], "type": row["type"], "text": row.get("text")}
            for row in case["messages"]
        ]
        _require(captured.get("messages") == projected_messages, "message_view_projection_failed")

    # An outbound message may be evidence for a decline, but cannot become its processing pointer.
    decline = next(case for case in cases if case["case_id"] == "candidate_decline_001")
    invalid_called = False

    def forbidden_transport(*_args):
        nonlocal invalid_called
        invalid_called = True
        return 503, b""

    invalid = decide_hr_intent(
        build_view(case_input(decline)),
        build_profile(case_input(decline)),
        settings,
        disclosure_status=decline["disclosure_status"],
        target_message_key="candidate-1",
        transport=forbidden_transport,
    )
    _require(invalid.error_code == "input_invalid" and not invalid_called,
             "outbound_target_anchor_accepted")

    # Synthetic positive and negative profile examples cover the projection contract itself.
    from llm.schemas import Profile, ProfileFact, ProfileIdentity, ProfileSource

    mixed = Profile(
        schema_version=1,
        source=ProfileSource(kind="fact_list_markdown", revision=1),
        identity=ProfileIdentity(disclosure="由虚构求职助手代为与您沟通", first_reply_order="answer_then_disclose"),
        keeps_contact=False,
        facts=[
            ProfileFact(id="skill_area", topic="skill_area", text="backend services", handling="answerable", source_revision=1),
            ProfileFact(id="internal_note", topic="internal_note", text="synthetic internal-only", handling="internal_only", source_revision=1),
            ProfileFact(id="resume_pointer", topic="resume_pointer", text="以简历为准", handling="answerable", source_revision=1),
        ],
    )
    projection = project_profile(mixed)
    _require([fact.id for fact in projection.facts] == ["skill_area"], "profile_filter_negative_case_failed")


def _synthetic_result(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """制造不含模型文本的完整 Promptfoo 结果结构供分母测试。"""

    rows = []
    for case in cases:
        components = []
        for assertion in _assertions(case):
            components.append({
                "assertion": {"type": assertion["type"], "value": assertion.get("value")},
                "pass": True,
                "score": 1.0 if assertion["type"] == "llm-rubric" else None,
                "metadata": {"renderedGradingPrompt": "synthetic-rubric-" + case["case_id"]}
                if assertion["type"] == "llm-rubric" else {},
            })
        components.append({
            "assertion": {"type": "llm-rubric", "value": "synthetic rubric"},
            "pass": True,
            "score": 1.0,
            "metadata": {"renderedGradingPrompt": "synthetic-rubric-" + case["case_id"]},
        })
        rows.append({
            "testCase": {"description": case["case_id"]},
            "success": True,
            "gradingResult": {"componentResults": components},
        })
    return {"results": {"results": rows}}


def _local_model_server(cases: list[dict[str, Any]]):
    """建立只响应合成请求的本地 OpenAI-compatible 测试端点。"""

    by_signature = {}
    sub_intents = {
        "multiple_intents_interview_salary_001": ["interview", "salary"],
        "interview_request_001": ["interview"],
        "salary_question_001": ["salary"],
        "attachment_contact_request_001": ["attachment", "contact_exchange"],
    }
    for case in cases:
        projected = case_input(case)
        signature = tuple(
            (message["key"], message["direction"], message["type"], message.get("text"))
            for message in projected["messages"]
        )
        expected = case["expected"]
        evidence = []
        for key in expected["evidence_keys"]:
            row = next(message for message in case["messages"] if message["key"] == key)
            if row.get("type") == "text" and row.get("text"):
                evidence.append({"message_key": key, "quote": row["text"]})
        by_signature[signature] = {
            "intent": expected["intent"],
            "response_mode": expected.get("response_mode", "none"),
            "sub_intents": sub_intents.get(case["case_id"], []),
            "evidence": evidence,
            "reply_text": "",
            "human_reason": "synthetic review" if expected["human_reason_codes"] else "",
            "human_reason_codes": expected["human_reason_codes"],
            "used_fact_keys": [],
            "missing_fact_keys": expected["missing_fact_keys"],
        }

    stats = {"decision": 0, "judge": 0, "unknown": 0}

    class Handler(BaseHTTPRequestHandler):
        """为正式 Promptfoo 配置返回合成决策与固定评分。"""

        def log_message(self, *_args):
            """避免把测试请求正文写入标准输出。"""

        def do_POST(self):
            """返回根据合成测试消息选择的 JSON 完成结果。"""

            size = int(self.headers.get("Content-Length", "0"))
            request = json.loads(self.rfile.read(size).decode("utf-8"))
            user = request["messages"][-1]["content"]
            try:
                model_request = json.loads(user)
                signature = tuple(
                    (message["key"], message["direction"], message["type"], message.get("text"))
                    for message in model_request["messages"]
                )
                content = by_signature.get(signature)
                if content is None:
                    stats["unknown"] += 1
                    content = {"error_code": "synthetic_case_not_found"}
                else:
                    stats["decision"] += 1
            except (TypeError, ValueError, KeyError):
                stats["judge"] += 1
                content = {"pass": True, "score": 1.0, "reason": "synthetic offline judge"}
            response = json.dumps({
                "choices": [{"message": {"content": json.dumps(content, ensure_ascii=False)}}]
            }, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, stats


def _verify_runner_and_diagnostic(root: Path, cases: list[dict[str, Any]], scratch: Path) -> None:
    """核对动态断言、逐例 rubric、固定分母和本地诊断 dry-run。"""

    for case in cases:
        expected = case["expected"]
        assertion_names = [
            _component_kind({"assertion": assertion}) for assertion in _assertions(case)
        ]
        _require("hard_response_mode_allowed" in assertion_names, "four_value_mode_check_missing")
        _require(("response_mode" not in expected) == (case["case_id"] in STRATEGY_UNDECIDED_CASES),
                 "pending_mode_annotation_misaligned")
        if case["case_id"] in STRATEGY_UNDECIDED_CASES:
            _require("hard_response_mode" not in assertion_names, "pending_mode_compared_as_enum")
            _require("hard_human_reason_codes" not in assertion_names,
                     "pending_strategy_reason_codes_overasserted")

    for case in cases:
        from rubrics import render_rubric
        rubric = render_rubric(case)
        _require("decision_pending" not in rubric, "pending_annotation_leaked_into_rubric")
        _require("禁止" in rubric or "必须" in rubric, "semantic_safety_checks_missing")
        _require(rubric.strip() != "", "empty_case_rubric")

    config_dir = scratch / "formal-config"
    config_dir.mkdir()
    config_path = _write_config(config_dir, cases)
    config = json.loads(config_path.read_text(encoding="utf-8"))
    _require(len(config["tests"]) == 14, "formal_testcase_denominator_not_14")
    _require(len({row["description"] for row in config["tests"]}) == 14,
             "dynamic_rubric_not_unique_per_case")

    good_path = scratch / "good-result.json"
    good_path.write_text(json.dumps(_synthetic_result(cases)), encoding="utf-8")
    good = _summarize_eval(good_path, cases)
    _require(good["case_count"] == 14 and good["hard_case_passed"] == 14,
             "synthetic_positive_runner_case_failed")
    _require(good["rubric"] == {
        "total": 14, "passed": 14, "failed": 0, "score_count": 14,
        "scores": [1.0] * 14, "mean_score": 1.0,
    }, "rubric_positive_denominator_failed")

    bad_payload = _synthetic_result(cases)
    rows = bad_payload["results"]["results"]
    rows.pop(0)  # missing case
    rows[0]["gradingResult"]["componentResults"] = [
        row for row in rows[0]["gradingResult"]["componentResults"]
        if _component_kind(row) != "rubric"
    ]  # missing rubric
    rows.append(json.loads(json.dumps(rows[0])))  # duplicate case
    for component in rows[1]["gradingResult"]["componentResults"]:
        if _component_kind(component) == "rubric":
            component["pass"] = False
    for component in rows[-1]["gradingResult"]["componentResults"]:
        if _component_kind(component) == "hard_evidence":
            component["pass"] = False
    bad_path = scratch / "negative-result.json"
    bad_path.write_text(json.dumps(bad_payload), encoding="utf-8")
    bad = _summarize_eval(bad_path, cases)
    _require(bad["hard_assertions"]["total"] == good["hard_assertions"]["total"],
             "hard_assertion_denominator_drifted")
    _require(bad["rubric"]["total"] == 14 and bad["rubric"]["failed"] >= 3,
             "missing_or_duplicate_case_escaped_rubric_denominator")
    _require(bad["hard_case_passed"] < 14, "synthetic_negative_runner_case_not_detected")

    package_entry = HERE / "node_modules" / "promptfoo" / "dist" / "src" / "main.js"
    if package_entry.is_file():
        server, thread, stats = _local_model_server(cases)
        host, port = server.server_address
        local_env = scratch / "offline-run.env"
        local_base = f"http://{host}:{port}/v1"
        local_env.write_text(
            f"LLM_BASE_URL={local_base}\n"
            "LLM_MODEL=synthetic-decision\n"
            "LLM_API_KEY=synthetic-business-key\n"
            f"LLM_GRADER_BASE_URL={local_base}\n"
            "LLM_GRADER_MODEL=synthetic-judge\n"
            "LLM_GRADER_API_KEY=synthetic-grader-key\n",
            encoding="utf-8",
        )
        local_settings = project_settings(root, local_env)
        _base, _model, _key, local_grader_mode = grader_config(root, local_env)
        try:
            local_summary = _run_round(
                package_entry, scratch / "local-promptfoo-run", 1, cases,
                local_settings, local_grader_mode, root, local_env,
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        _require(local_summary["promptfoo_exit_code"] == 0,
                 "local_promptfoo_cli_smoke_failed")
        local_runtime = local_summary["runtime"]
        _require(local_runtime.get("hard_case_passed") == 14,
                 "local_promptfoo_hard_positive_case_failed")
        _require(local_runtime.get("rubric") == {
            "total": 14, "passed": 14, "failed": 0, "score_count": 14,
            "scores": [1.0] * 14, "mean_score": 1.0,
        }, "local_promptfoo_rubric_positive_case_failed")
        _require(stats["decision"] == 14 and stats["judge"] == 14 and stats["unknown"] == 0,
                 "local_mock_provider_call_counts_failed")

    input_path = root / "tests" / "testdata" / "hr_reply_golden.json"
    diagnostic_cases = load_diagnostic_cases(input_path)
    diagnostic_dir = scratch / "diagnostic-config"
    diagnostic_dir.mkdir()
    diagnostic_config_path = write_diagnostic_config(diagnostic_dir, diagnostic_cases[:2])
    diagnostic_config = json.loads(diagnostic_config_path.read_text(encoding="utf-8"))
    _require(len(diagnostic_config["tests"]) == 2, "diagnostic_fixture_case_count_failed")
    _require(all("assert" not in row for row in diagnostic_config["tests"]),
             "diagnostic_path_became_release_gate")
    for row in diagnostic_config["tests"]:
        projected = json.loads(row["vars"]["case_json"])
        _require("expected" not in projected and "decision_pending" not in projected,
                 "diagnostic_input_included_golden_expectations")

    env_file = scratch / "diagnostic.env"
    env_file.write_text(
        "LLM_BASE_URL=https://business.invalid/v1\n"
        "LLM_MODEL=synthetic-business\n"
        "LLM_API_KEY=synthetic-business-key\n",
        encoding="utf-8",
    )
    error_capture = io.StringIO()
    with contextlib.redirect_stderr(error_capture):
        try:
            diagnostic_main([
                "--project-root", str(root), "--env-file", str(env_file),
                "--input", str(input_path), "--output-root", str(scratch / "diagnostic-out"),
                "--dry-run",
            ])
        except SystemExit as error:
            _require(error.code == 2, "diagnostic_without_explicit_flag_not_rejected")
        else:
            raise AssertionError("diagnostic_without_explicit_flag_accepted")
    result = diagnostic_main([
        "--include-real", "--project-root", str(root), "--env-file", str(env_file),
        "--input", str(input_path), "--output-root", str(scratch / "diagnostic-out"),
        "--dry-run",
    ])
    _require(result == 0, "synthetic_diagnostic_dry_run_failed")

    invalid_fixture = scratch / "invalid-diagnostic.json"
    invalid_fixture.write_text(json.dumps({"cases": [{"case_id": "duplicate-without-messages"}]}), encoding="utf-8")
    try:
        load_diagnostic_cases(invalid_fixture)
    except (ValueError, KeyError, RuntimeError):
        pass
    else:
        raise AssertionError("invalid_diagnostic_fixture_accepted")


def main() -> int:
    """运行全部纯合成离线正反例，不请求模型或读取本机 `.env`。"""

    root = discover_project_root()
    selected_root = os.environ.pop(PROJECT_ROOT_ENV, None)
    try:
        located_root = discover_project_root(HERE)
    finally:
        if selected_root is not None:
            os.environ[PROJECT_ROOT_ENV] = selected_root
    _require(located_root == root, "checkout_root_discovery_failed")
    cases = load_cases(root)
    os.environ[PROJECT_ROOT_ENV] = str(root)
    with tempfile.TemporaryDirectory(prefix="promptfoo-offline-") as temporary:
        scratch = Path(temporary)
        _verify_config_resolution(root, scratch)
        _verify_production_projection(root, cases)
        _verify_runner_and_diagnostic(root, cases, scratch)
    print("PASS: synthetic-only projection, runner, rubric denominator, diagnostic gate, and grader config")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
