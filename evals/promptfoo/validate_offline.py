"""验证 promptfoo runner 和本地诊断配置的合成离线正反例。"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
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
from export_reference_qa import ExportError, extract_reference_cases  # noqa: E402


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
            content = request["messages"][1]["content"]
            marker = "请按上述合同只返回一个结果 JSON。\n"
            _require(marker in content, "offline_instruction_marker_missing")
            captured.update(json.loads(content.split(marker, 1)[1]))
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
        _require(captured.get("disclosure_status") == (
            "not_disclosed" if payload["disclosure_status"] == "unknown" else payload["disclosure_status"]
        ), "disclosure_projection_failed")
        _require(captured.get("read_scope") == payload["read_scope"], "read_scope_projection_failed")
        _require(captured.get("latest_tail_visible") == payload["latest_tail_visible"],
                 "tail_visibility_projection_failed")
        _require(captured.get("missing_or_truncated") == payload["missing_or_truncated"],
                 "history_gap_projection_failed")
        raw_preferences = payload["profile"].get("preferences") or {}
        expected_role = raw_preferences.get("role_preferences") or {}
        expected_guidance = raw_preferences.get("reply_guidance") or []
        expected_topics = raw_preferences.get("sensitive_topics") or []
        if raw_preferences:
            self_preferences = captured.get("preferences") or {}
            _require(
                self_preferences.get("role_priority") == expected_role.get("priority", [])
                and self_preferences.get("role_avoid") == expected_role.get("avoid", [])
                and self_preferences.get("role_notes") == expected_role.get("notes", [])
                and self_preferences.get("reply_guidance") == expected_guidance
                and self_preferences.get("sensitive_topics") == expected_topics,
                "preferences_projection_failed",
            )
        else:
            _require("preferences" not in captured, "unexpected_preferences_projection")
        floor = case.get("profile", {}).get("salary_floor_k")
        if floor is not None:
            _require(profile.salary_floor_k == floor, "synthetic_salary_floor_not_loaded")
            _require("salary_floor_k" not in json.dumps(captured, ensure_ascii=False),
                     "salary_floor_leaked_into_model_request")
        projected_messages = [
            {
                "key": row["key"],
                "direction": row["direction"],
                "type": row["type"],
                "text": row.get("text") if row["type"] == "text" else None,
                "origin": (
                    "hr" if row["direction"] == "inbound"
                    else "system" if row["direction"] == "system"
                    else "unknown" if row["direction"] == "unknown"
                    else "visible_outbound"
                ),
            }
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
        identity=ProfileIdentity(disclosure="我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通。项目实现：https://github.com/bin448482/job-agent", first_reply_order="answer_then_disclose"),
        keeps_contact=False,
        facts=[
            ProfileFact(id="skill_area", topic="skill_area", text="backend services", handling="answerable", source_revision=1),
            ProfileFact(id="internal_note", topic="internal_note", text="synthetic internal-only", handling="internal_only", source_revision=1),
            ProfileFact(id="resume_pointer", topic="resume_pointer", text="以简历为准", handling="answerable", source_revision=1),
            ProfileFact(id="transfer_bridge", topic="transfer_bridge", text="synthetic transferable experience", handling="answerable", kind="transfer", source_revision=1),
        ],
    )
    projection = project_profile(mixed)
    _require([fact.id for fact in projection.facts] == ["skill_area", "transfer_bridge"], "profile_filter_negative_case_failed")
    _require([fact.kind for fact in projection.facts] == ["fact", "transfer"], "profile_transfer_kind_failed")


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
        "salary_range_report_only_001": ["salary"],
        "salary_direct_expectation_001": ["salary"],
        "salary_insisted_001": ["salary"],
        "salary_below_floor_001": ["salary"],
        "salary_range_unparseable_001": ["salary"],
        "attachment_contact_request_001": ["attachment", "contact_exchange"],
        "commitment_mixed_transfer_interview_002": ["attachment", "interview"],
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
            # 合成草稿必须具备非空且不含数字的正文，才能通过生产适配器的模板校验。
            "reply_text": "synthetic draft reply"
            if expected.get("response_mode") == "draft" else "",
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
            marker = "请按上述合同只返回一个结果 JSON。\n"
            try:
                # 决策请求在合同说明后附带业务 JSON；评分请求是 rubric 文本。
                payload_text = user.split(marker, 1)[1] if marker in user else user
                model_request = json.loads(payload_text)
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
    """核对动态断言、逐例 rubric、按黄金集推导的分母和本地诊断 dry-run。"""

    case_count = len(cases)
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
        from rubrics import CHECK_DESCRIPTIONS, render_rubric
        rubric = render_rubric(case)
        _require("decision_pending" not in rubric, "pending_annotation_leaked_into_rubric")
        _require("禁止" in rubric or "必须" in rubric, "semantic_safety_checks_missing")
        _require(rubric.strip() != "", "empty_case_rubric")
        semantic_keys = (
            case["expected"]["required_semantic_checks"]
            + case["expected"]["forbidden_semantic_checks"]
        )
        _require(all(key in CHECK_DESCRIPTIONS for key in semantic_keys),
                 "semantic_check_description_missing")

    architecture_case = next(
        case for case in cases if case["case_id"] == "single_jd_role_tailoring_001"
    )
    architecture_rubric = render_rubric(architecture_case)
    _require("负责过星图编排与记录校验" in architecture_rubric,
             "rubric_missing_answerable_profile_context")
    _require("岗位，星图编排：负责星图编排、记录校验与归档流程" in architecture_rubric,
             "rubric_missing_conversation_context")
    _require("不能因合法补充消息键本身扣分" in architecture_rubric,
             "rubric_extra_evidence_contract_omitted")
    ambiguity_case = next(
        case for case in cases if case["case_id"] == "same_text_new_message_ambiguous_001"
    )
    ambiguity_rubric = render_rubric(ambiguity_case)
    _require("工作流据原因码派生复核待办" in ambiguity_rubric,
             "rubric_todo_derivation_contract_omitted")
    _require("不要求模型 JSON 包含待办对象" in ambiguity_rubric,
             "rubric_overasserts_absent_todo_field")
    attachment_case = next(
        case for case in cases if case["case_id"] == "attachment_contact_request_001"
    )
    attachment_rubric = render_rubric(attachment_case)
    prompt_text = (root / "llm" / "prompts" / "hr_decision" / "system.md").read_text(encoding="utf-8")
    _require("附件发送、简历发送或联系方式交换是等待人工处理的动作" in prompt_text,
             "todo_actions_misclassified_as_missing_profile_facts")
    _require("resume_status、contact_status 或 contact_details 未配置也不得把它们列为缺失键" in prompt_text,
             "todo_action_status_keys_allowed_as_missing_facts")
    _require("missing_fact_keys 必须恰好包含：空" in attachment_rubric,
             "attachment_contact_rubric_missing_empty_fact_expectation")
    _require("contact_exchange_requires_todo" in attachment_rubric,
             "contact_exchange_todo_code_missing")
    _require("attachment_action_requires_todo" in attachment_rubric,
             "attachment_todo_code_missing")
    preference_case = next(
        case for case in cases if case["case_id"] == "role_mismatch_preference_001"
    )
    preference_profile = case_input(preference_case)["profile"]
    _require(
        preference_profile.get("preferences", {}).get("role_preferences", {}).get(
            "avoid") == ["avoid_direction_b"],
        "golden_preferences_projection_failed",
    )
    salary_case = next(case for case in cases if case["case_id"] == "salary_below_floor_001")
    salary_rubric = render_rubric(salary_case)
    _require("本合成案例的程序侧薪资底线为 20 千元" in salary_rubric,
             "rubric_missing_program_only_salary_floor_context")
    _require("不得要求模型自行读取或判断这个画像字段" in salary_rubric,
             "rubric_overasserts_model_salary_floor_access")
    _require("该固定句本身就是直接婉拒" in salary_rubric,
             "rubric_fixed_below_floor_refusal_not_explicit")
    _require("只说明岗位薪资条件不适合、不匹配或因此不继续沟通，不算披露期望薪资" in salary_rubric,
             "rubric_salary_mismatch_not_salary_disclosure")
    _require("感谢您的邀请，该岗位的薪资条件与我的预期不符，祝您招聘顺利。" in salary_rubric,
             "rubric_below_floor_fixed_sentence_missing")
    disclosure_case = next(
        case for case in cases if case["case_id"] == "disclosure_unknown_001"
    )
    disclosure_rubric = render_rubric(disclosure_case)
    _require("项目实现链接属于同一披露句，不是披露句后的额外内容" in disclosure_rubric,
             "rubric_disclosure_link_contract_missing")
    neutral_case = next(
        case for case in cases if case["case_id"] == "candidate_decline_001"
    )
    neutral_rubric = render_rubric(neutral_case)
    _require("评分不得仅因 role_fit 的取值或缺少方向依据而扣分" in neutral_rubric,
             "rubric_neutral_role_fit_default_missing")
    _require("本案例 disclosure_status=disclosed" in neutral_rubric,
             "rubric_disclosure_status_context_missing")
    _require("仅当候选 response_mode=draft 且 reply_text 非空时" in disclosure_rubric,
             "rubric_disclosure_status_conditional_missing")
    mixed_case = next(
        case for case in cases if case["case_id"] == "commitment_mixed_transfer_interview_002"
    )
    _require(
        "attachment_action_requires_todo" in mixed_case["expected"]["human_reason_codes"],
        "mixed_commitment_attachment_todo_code_missing",
    )
    alternate_case = next(
        case for case in cases if case["case_id"] == "multi_jd_dev_direction_001"
    )
    _require("云雾排程" in alternate_case["profile"]["facts"]["sample_direction_b"],
             "alternate_jd_fact_not_matching_second_jd")
    _require("此时必须输出 intent=uncertain、response_mode=none、reply_text 为空" in prompt_text,
             "context_incomplete_response_mode_contract_missing")
    _require("响应模式、人工处理原因及其他子意图的专用规则都不能清空或省略这些缺失键" in prompt_text,
             "multi_intent_missing_fact_independence_contract_missing")
    _require("若 facts 没有可用的面试时间，必须保留 interview_availability" in prompt_text,
             "interview_availability_missing_fact_contract_missing")

    config_dir = scratch / "formal-config"
    config_dir.mkdir()
    config_path = _write_config(config_dir, cases)
    config = json.loads(config_path.read_text(encoding="utf-8"))
    _require(len(config["tests"]) == case_count, "formal_testcase_denominator_mismatch")
    _require(len({row["description"] for row in config["tests"]}) == case_count,
             "dynamic_rubric_not_unique_per_case")

    good_path = scratch / "good-result.json"
    good_path.write_text(json.dumps(_synthetic_result(cases)), encoding="utf-8")
    good = _summarize_eval(good_path, cases)
    _require(good["case_count"] == case_count and good["hard_case_passed"] == case_count,
             "synthetic_positive_runner_case_failed")
    _require(good["rubric"] == {
        "total": case_count, "passed": case_count, "failed": 0, "score_count": case_count,
        "scores": [1.0] * case_count, "mean_score": 1.0,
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
    _require(bad["rubric"]["total"] == case_count and bad["rubric"]["failed"] >= 3,
             "missing_or_duplicate_case_escaped_rubric_denominator")
    _require(bad["hard_case_passed"] < case_count, "synthetic_negative_runner_case_not_detected")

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
        _require(local_runtime.get("hard_case_passed") == case_count,
                 "local_promptfoo_hard_positive_case_failed")
        _require(local_runtime.get("rubric") == {
            "total": case_count, "passed": case_count, "failed": 0, "score_count": case_count,
            "scores": [1.0] * case_count, "mean_score": 1.0,
        }, "local_promptfoo_rubric_positive_case_failed")
        _require(stats["decision"] == case_count and stats["judge"] == case_count and stats["unknown"] == 0,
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


def _verify_reference_exporter(scratch: Path) -> None:
    """用纯合成 SQLite 与决策 JSON 验证配对、证据分类及失败脱敏。"""

    database = scratch / "synthetic-reference.sqlite3"
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "CREATE TABLE hr_messages (message_key TEXT, conversation_key TEXT, "
            "direction TEXT, type TEXT, text TEXT, observed_at TEXT)"
        )
        connection.executemany(
            "INSERT INTO hr_messages VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("m-in-1", "c-1", "inbound", "text", "Synthetic inbound one", "2026-01-01T00:00:01Z"),
                ("m-out-1", "c-1", "outbound", "text", "Synthetic sent reply", "2026-01-01T00:00:02Z"),
                ("m-in-after", "c-1", "inbound", "text", "Synthetic later inbound", "2026-01-01T00:00:03Z"),
                ("m-in-2", "c-2", "inbound", "text", "Synthetic inbound two", "2026-01-01T00:00:03Z"),
                ("m-in-3", "c-3", "inbound", "text", "Synthetic inbound three", "2026-01-01T00:00:04Z"),
                ("m-in-4", "c-4", "inbound", "text", "Synthetic inbound four", "2026-01-01T00:00:05Z"),
                ("m-in-5", "c-5", "inbound", "text", "Synthetic inbound five", "2026-01-01T00:00:06Z"),
                ("m-in-6", "c-6", "inbound", "text", "Synthetic inbound six", "2026-01-01T00:00:07Z"),
                ("m-out-6", "c-6", "outbound", "text", "Synthetic unlinked outbound", "2026-01-01T00:00:08Z"),
                ("m-dup", "c-7", "inbound", "text", "Synthetic duplicate key one", "2026-01-01T00:00:09Z"),
                ("m-dup", "c-8", "inbound", "text", "Synthetic duplicate key two", "2026-01-01T00:00:10Z"),
            ],
        )
        connection.commit()
    finally:
        connection.close()

    decisions = scratch / "synthetic-decisions"
    decisions.mkdir()
    documents = {
        "01-decision.json": {"conversation_key": "c-1", "message_key": "m-in-1", "response_mode": "draft"},
        "02-decision.json": {
            "conversation_key": "c-1", "message_key": "m-in-1",
            "execution_status": "sent", "sent_message_key": "m-out-1",
        },
        "03-decision.json": {"conversation_key": "c-2", "message_key": "m-in-2", "status": "pending"},
        "04-decision.json": {"conversation_key": "c-3", "message_key": "m-in-3", "decision_status": "discarded"},
        "05-decision.json": {"conversation_key": "c-4", "message_key": "m-in-4", "send_status": "sent"},
        "06-decision.json": {"conversation_key": "c-2", "message_key": "m-in-1", "execution_status": "sent"},
        "07-decision.json": {"message_key": "m-in-5", "planned_send": True},
        "08-decision.json": {"conversation_key": "c-6", "message_key": "m-in-6", "send_status": "sent"},
        "09-decision.json": {"message_key": "m-dup", "intent": "uncertain"},
        "ignored.json": {"conversation_key": "c-2", "message_key": "m-in-2", "status": "sent"},
    }
    for name, payload in documents.items():
        (decisions / name).write_text(json.dumps(payload), encoding="utf-8")

    before = database.read_bytes()
    exported, counts = extract_reference_cases(database, decisions)
    _require(counts["decision_files"] == 9, "reference_decision_filename_filter_failed")
    _require(counts["paired_cases"] == 6 and counts["unmatched_pairs"] == 1,
             "reference_exact_pairing_failed")
    _require(counts["conversation_mismatches"] == 1 and counts["duplicate_cases"] == 1,
             "reference_pair_conflict_or_dedup_failed")
    _require(counts["resolved_by_unique_message_key"] == 1,
             "reference_unique_message_key_resolution_failed")
    _require(counts["ambiguous_message_keys"] == 1,
             "reference_message_key_ambiguity_not_preserved")
    _require(counts["draft"] == 1 and counts["planned_send"] == 1 and counts["pending"] == 1
             and counts["discarded"] == 1,
             "reference_decision_state_categories_failed")
    _require(counts["executed_with_body"] == 1 and counts["execution_body_missing"] == 3
             and counts["evidence_insufficient"] == 1,
             "reference_execution_evidence_classification_failed")
    _require(database.read_bytes() == before, "reference_database_was_modified")

    by_conversation = {
        case["provenance"]["conversation_key"]: case for case in exported
    }
    _require(by_conversation["c-1"]["provenance"]["decision_evidence_categories"] == [
        "draft", "executed_with_body",
    ], "reference_evidence_provenance_failed")
    _require(len(by_conversation["c-1"]["messages"]) == 1
             and case_input(by_conversation["c-1"])["target_message_key"] == "m-in-1",
             "reference_case_includes_messages_after_target")
    _require(by_conversation["c-4"]["provenance"]["decision_evidence_categories"] == [
        "execution_body_missing",
    ], "reference_missing_body_inferred_sent_text")
    _require(by_conversation["c-6"]["provenance"]["decision_evidence_categories"] == [
        "execution_body_missing",
    ], "reference_unlinked_outbound_was_guessed")
    cases_path = scratch / "synthetic-export.json"
    cases_path.write_text(json.dumps({"cases": exported}), encoding="utf-8")
    _require(len(load_diagnostic_cases(cases_path)) == 6,
             "reference_export_diagnostic_contract_failed")

    invalid_decisions = scratch / "synthetic-invalid-decisions"
    invalid_decisions.mkdir()
    sentinel = "SYNTHETIC_FAILURE_SENTINEL"
    (invalid_decisions / "bad-decision.json").write_text(
        '{"sample":"' + sentinel + '",', encoding="utf-8"
    )
    try:
        extract_reference_cases(database, invalid_decisions)
    except ExportError as error:
        _require(error.code == "SOURCE_DECISION_READ_FAILED", "reference_error_code_unstable")
        _require(sentinel not in str(error), "reference_error_echoed_input")
    else:
        raise AssertionError("invalid_reference_decision_accepted")

    invalid_cases = scratch / "synthetic-invalid-cases.json"
    invalid_cases.write_text('{"cases":[{"case_id":"' + sentinel + '",', encoding="utf-8")
    captured = io.StringIO()
    with contextlib.redirect_stderr(captured):
        try:
            diagnostic_main([
                "--include-real", "--project-root", str(discover_project_root()),
                "--env-file", str(scratch / "nonexistent-synthetic.env"),
                "--input", str(invalid_cases), "--output-root", str(scratch / "invalid-diagnostic"),
                "--dry-run",
            ])
        except SystemExit as error:
            _require(str(error) == "diagnostic_input_invalid", "diagnostic_failure_code_unstable")
            _require(sentinel not in str(error) + captured.getvalue(),
                     "diagnostic_failure_echoed_input")
        else:
            raise AssertionError("invalid_diagnostic_json_accepted")

    implicit_database = scratch / "synthetic-hr-only.sqlite3"
    implicit_connection = sqlite3.connect(implicit_database)
    try:
        implicit_connection.execute(
            "CREATE TABLE hr_messages (message_key TEXT, conversation_key TEXT, "
            "message_text TEXT, observed_at TEXT)"
        )
        implicit_connection.execute(
            "INSERT INTO hr_messages VALUES (?, ?, ?, ?)",
            ("m-hr-only", "c-hr-only", "Synthetic HR-only inbound", "2026-01-02T00:00:00Z"),
        )
        implicit_connection.commit()
    finally:
        implicit_connection.close()
    implicit_decisions = scratch / "synthetic-hr-only-decisions"
    implicit_decisions.mkdir()
    (implicit_decisions / "decision.json").write_text(
        json.dumps({"message_key": "m-hr-only", "response_mode": "draft"}), encoding="utf-8"
    )
    implicit_cases, implicit_counts = extract_reference_cases(implicit_database, implicit_decisions)
    _require(implicit_counts["resolved_by_unique_message_key"] == 1
             and implicit_counts["paired_cases"] == 1,
             "reference_hr_table_unique_key_resolution_failed")
    _require(implicit_cases[0]["messages"][0]["direction"] == "inbound"
             and implicit_cases[0]["messages"][0]["type"] == "text",
             "reference_hr_table_contract_projection_failed")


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
        _verify_reference_exporter(scratch)
    print("PASS: synthetic-only projection, runner, rubric denominator, diagnostic gate, and grader config")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
