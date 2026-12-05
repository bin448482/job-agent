"""使用现有 OpenAI 兼容配置生成只基于职位事实的初次招呼。"""

from __future__ import annotations

import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from config.settings import Settings


class LLMError(Exception):
    """提供不包含响应正文、Authorization 或密钥的生成失败原因。"""

    def __init__(self, reason: str) -> None:
        """只保存稳定原因码，避免错误输出包含服务端敏感内容。"""

        self.reason = reason
        super().__init__(reason)


def validate_llm_settings(settings: Settings) -> None:
    """在任何设备操作前核验现有 LLM endpoint、model、key 和超时配置。"""

    if not settings.llm_base_url or not settings.llm_model or not settings.llm_api_key:
        raise LLMError("llm_config_missing")
    parsed = urlsplit(settings.llm_base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
        raise LLMError("llm_config_invalid")
    if parsed.query or parsed.fragment:
        raise LLMError("llm_config_invalid")


def _completion_url(base_url: str) -> str:
    """把现有兼容 base URL 转成 chat completions endpoint。"""

    base = base_url.rstrip("/")
    return base + "/chat/completions" if base.endswith("/v1") else base + "/v1/chat/completions"


def compose_greeting(
    job: object,
    settings: Settings,
    *,
    timeout_s: float | None = None,
) -> str:
    """只提交已采职位字段和招呼约束，返回单条非空纯文本招呼。"""

    validate_llm_settings(settings)
    fields = {
        "title": getattr(getattr(job, "ref", None), "title", None),
        "company": getattr(getattr(job, "ref", None), "company", None),
        "salary": getattr(job, "salary", None),
        "location": getattr(job, "location", None),
        "experience": getattr(job, "experience", None),
        "education": getattr(job, "education", None),
        "description": getattr(job, "description", None),
    }
    facts = {name: value for name, value in fields.items() if isinstance(value, str) and value.strip()}
    if not facts.get("title") or not facts.get("company"):
        raise LLMError("job_facts_incomplete")
    payload = {
        "model": settings.llm_model,
        "messages": [
            {
                "role": "system",
                "content": (
                    "请为求职者生成一条简短、自然的中文初次招呼。"
                    "只依据给出的职位事实表达对岗位的兴趣；没有提供的个人经历、技能和成绩一律不得编造。"
                    "只输出招呼正文，不加引号、标题或解释。"
                ),
            },
            {"role": "user", "content": json.dumps(facts, ensure_ascii=False)},
        ],
        "temperature": 0.4,
    }
    request = Request(
        _completion_url(settings.llm_base_url),
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {settings.llm_api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    timeout = settings.llm_timeout_s if timeout_s is None else min(settings.llm_timeout_s, timeout_s)
    if timeout <= 0:
        raise LLMError("time_budget_reached")
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read(1_000_001)
    except (HTTPError, URLError, TimeoutError, OSError):
        raise LLMError("llm_request_failed") from None
    if len(raw) > 1_000_000:
        raise LLMError("llm_response_invalid")
    try:
        result = json.loads(raw.decode("utf-8"))
        content = result["choices"][0]["message"]["content"]
    except (UnicodeDecodeError, json.JSONDecodeError, KeyError, IndexError, TypeError):
        raise LLMError("llm_response_invalid") from None
    if not isinstance(content, str) or not content.strip():
        raise LLMError("llm_response_empty")
    greeting = content.strip()
    if "\n" in greeting or "\r" in greeting or len(greeting) > 500:
        raise LLMError("llm_response_invalid")
    return greeting
