"""Promptfoo provider：用 skill 指令和合成用户消息调用 OpenAI 兼容模型。"""

from __future__ import annotations

import json
import os
import socket
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
PROMPTFOO_DIR = HERE.parent / "promptfoo"
sys.path.insert(0, str(PROMPTFOO_DIR))
from _support import ENV_FILE_ENV, PROJECT_ROOT_ENV, project_settings, record_call  # noqa: E402

from common import project_root_from, skill_text  # noqa: E402


def _input(prompt: Any, context: Any) -> tuple[str, list[str], str]:
    """从 Promptfoo 上下文提取 skill ID、用户消息和案例编号。"""

    variables = context.get("vars", {}) if isinstance(context, dict) else {}
    payload: dict[str, Any] = variables if isinstance(variables, dict) else {}
    case_id = payload.get("case_id", "unknown")
    if not payload.get("user_messages"):
        try:
            parsed = json.loads(prompt)
        except (TypeError, ValueError):
            parsed = {}
        if isinstance(parsed, dict):
            payload = parsed
    skill_id = payload.get("skill_id")
    messages = payload.get("user_messages")
    if case_id == "unknown":
        case_id = payload.get("case_id", "unknown")
    if not isinstance(skill_id, str) or not isinstance(messages, list) or any(not isinstance(item, str) for item in messages):
        raise RuntimeError("skill_request_invalid")
    return skill_id, messages, case_id if isinstance(case_id, str) else "unknown"


def call_api(prompt, options, context):
    """发送不含案例元数据的 skill 请求，失败时仅返回稳定错误码。"""

    try:
        skill_id, user_messages, case_id = _input(prompt, context)
        project_root = Path(os.environ.get(PROJECT_ROOT_ENV, project_root_from())).resolve()
        env_path = os.environ.get(ENV_FILE_ENV)
        settings = project_settings(project_root, env_path)
        skill_root = Path(os.environ.get("SKILL_EVAL_SKILL_ROOT", str(project_root))).resolve()
        system_prompt = skill_text(skill_root, skill_id)
        body = json.dumps({
            "model": settings.llm_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                *({"role": "user", "content": message} for message in user_messages),
            ],
        }, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        request = urllib.request.Request(
            settings.llm_base_url.rstrip("/") + "/chat/completions",
            data=body,
            headers={"Authorization": "Bearer " + settings.llm_api_key, "Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=settings.llm_timeout_s) as response:
                status, response_body = response.status, response.read(16_385)
        except urllib.error.HTTPError as error:
            record_call("skill_provider", case_id, "http_" + str(error.code))
            return {"output": "__ERROR__:skill_http_error"}
        if status < 200 or status >= 300 or len(response_body) > 16_384:
            record_call("skill_provider", case_id, "response_invalid")
            return {"output": "__ERROR__:skill_response_invalid"}
        envelope = json.loads(response_body.decode("utf-8"))
        content = envelope["choices"][0]["message"]["content"]
        if not isinstance(content, str):
            raise ValueError("content_invalid")
        record_call("skill_provider", case_id, "ok")
        return {"output": content}
    except (TimeoutError, socket.timeout):
        record_call("skill_provider", "unknown", "timeout")
        return {"output": "__ERROR__:skill_timeout"}
    except Exception as error:
        code = str(error) if str(error).startswith("skill_") else "skill_provider_failed"
        record_call("skill_provider", "unknown", code)
        return {"output": "__ERROR__:" + code}
