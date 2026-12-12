"""离线验证 skill 评估骨架、请求投影和本地假模型冒烟。"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
import sys
sys.path.insert(0, str(HERE))

from common import load_skill_cases, projected_case, project_root_from, skill_text  # noqa: E402
import skill_provider  # noqa: E402


class _Handler(BaseHTTPRequestHandler):
    """接收本地合成 Chat Completions 请求并返回固定文本。"""

    requests: list[dict] = []

    def do_POST(self):  # noqa: N802
        """记录请求 JSON；响应不含真实数据。"""

        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        self.__class__.requests.append(body)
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


def main() -> int:
    """创建临时纯合成 fixture，完成 schema 和 127.0.0.1 provider 冒烟。"""

    root = project_root_from()
    checked_cases = [path for path in HERE.iterdir() if path.is_dir() and (path / "cases.json").is_file()]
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
                "must_exclude": ["forbidden"],
                "must_not_match": ["(?i)secret"],
                "rubric": ["The answer is concise."],
            }],
        }
        cases_path.write_text(json.dumps(payload), encoding="utf-8")
        loaded = load_skill_cases(cases_path)
        _require(loaded["synthetic_only"] is True, "synthetic_only_not_enforced")
        _require(loaded["skill_id"] == "synthetic-skill", "skill_id_not_loaded")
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

        _Handler.requests = []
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
        os.environ.update({"PROMPTFOO_PROJECT_ROOT": str(root), "PROMPTFOO_ENV_FILE": str(env_path), "SKILL_EVAL_SKILL_ROOT": str(skill_root), "PROMPTFOO_EVENTS": str(scratch / "events.jsonl")})
        try:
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
        _require(result == {"output": "Synthetic skill response"}, "provider_smoke_output_failed")
        _require(len(_Handler.requests) == 1, "provider_smoke_request_count_failed")
        request = _Handler.requests[0]
        messages = request.get("messages", [])
        _require(messages and messages[0].get("role") == "system", "provider_system_prompt_missing")
        _require(messages[0].get("content") == skill_file.read_text(encoding="utf-8"), "provider_skill_prompt_mismatch")
        _require("rubric" not in messages[0].get("content", "").lower(), "provider_prompt_contains_rubric")
        _require(all("expected" not in message.get("content", "") for message in messages), "provider_prompt_contains_expected")
    if checked_cases:
        print("PASS: skill schema, synthetic projection, and localhost provider smoke")
    else:
        print("SKIP: no checked-in skill case directories; synthetic fixture schema and localhost provider smoke passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
