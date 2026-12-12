"""Promptfoo provider：使用同一主树 `.env` 的专用或回退模型执行 rubric 评分。"""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from _support import ProviderRequestError, get_case_id, grader_config, post_json_with_retry, project_settings, record_call


def call_api(prompt, options, context):
    """把逐案 rubric 发送到评分模型，并只返回严格评分 JSON。"""

    case_id = get_case_id(context, prompt)
    try:
        base_url, model, api_key, _ = grader_config()
        settings = project_settings()
        body = json.dumps({
            "model": model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": "你是严格的合成评估裁判。只根据逐案 rubric 检查候选 JSON。只返回 JSON 对象，字段为 pass（布尔值）、score（0 到 1 数字）、reason（简短字符串）。达到全部标准时 pass=true 且 score 至少 0.8。"},
                {"role": "user", "content": prompt},
            ],
        }, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        request = urllib.request.Request(
            base_url.rstrip("/") + "/chat/completions",
            data=body,
            headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "job-agent/1.0"},
            method="POST",
        )
        status, response_body = post_json_with_retry(request, settings.llm_timeout_s)
        if status < 200 or status >= 300 or len(response_body) > 16_384:
            raise ValueError("response_invalid")
        try:
            envelope = json.loads(response_body.decode("utf-8"))
            content = envelope["choices"][0]["message"]["content"]
            parsed = json.loads(content)
        except (KeyError, IndexError, TypeError, UnicodeDecodeError, ValueError):
            raise ValueError("response_invalid") from None
        if (
            not isinstance(parsed, dict)
            or type(parsed.get("pass")) is not bool
            or not isinstance(parsed.get("score"), (int, float))
            or not isinstance(parsed.get("reason"), str)
            or not 0 <= parsed["score"] <= 1
        ):
            raise ValueError("response_invalid")
        record_call("judge_provider", case_id, "ok")
        return {"output": json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))}
    except ProviderRequestError as error:
        record_call("judge_provider", case_id, str(error))
        raise RuntimeError(str(error)) from None
    except Exception as error:
        code = str(error) if str(error) == "response_invalid" else "provider_error"
        record_call("judge_provider", case_id, code)
        raise RuntimeError(code) from None
