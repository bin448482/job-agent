"""发送受限 OpenAI-compatible JSON 请求并归一化所有外部错误。

文本调用保持原 payload；可选 PNG 输入以标准 image_url data URL 与 JSON 文本
一起放入同一条 user 消息。PNG 必须带标准签名且不超过 4 MiB。
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, ValidationError

from config.settings import Settings

MAX_RESPONSE_BYTES = 16_384
MAX_ENVELOPE_BYTES = 256 * 1024
MAX_IMAGE_BYTES = 4 * 1024 * 1024
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# 兼容服务的 Cloudflare/WAF 会拒绝默认 Python-urllib User-Agent（Error 1010）；
# 显式声明应用身份，避免把客户端指纹误判为被封禁的浏览器签名。
_USER_AGENT = "job-agent/1.0"

Transport = Callable[[str, Mapping[str, str], bytes, float], tuple[int, bytes]]


class _ChatMessage(BaseModel):
    """解析兼容服务的消息封套，同时允许供应商附加元数据。"""

    model_config = ConfigDict(extra="allow", strict=True)
    content: str | None


class _Choice(BaseModel):
    """解析一条候选完成结果。"""

    model_config = ConfigDict(extra="allow", strict=True)
    message: _ChatMessage


class _Envelope(BaseModel):
    """解析兼容服务的标准 choices 外层封套。"""

    model_config = ConfigDict(extra="allow", strict=True)
    choices: list[_Choice]


@dataclass(frozen=True)
class JsonCallResult:
    """只返回解析后的 JSON 值或稳定错误码，不保留响应正文。"""

    value: object | None = field(default=None, repr=False)
    error_code: str | None = None


class DuplicateJsonKey(ValueError):
    """标记 JSON 中出现同名对象键。"""


def validate_llm_settings(settings: Settings) -> str | None:
    """验证当前模型连接配置并只返回稳定原因码。"""

    if not settings.llm_base_url or not settings.llm_model or not settings.llm_api_key:
        return "llm_config_missing"
    parsed = urlsplit(settings.llm_base_url)
    if (parsed.scheme not in {"http", "https"} or not parsed.netloc
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        return "llm_config_invalid"
    return None


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """拒绝重复对象键，避免调用方或模型利用后值覆盖制造歧义。"""

    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateJsonKey
        result[key] = value
    return result


def _reject_non_finite(_value: str) -> None:
    """拒绝 JSON 标准之外的 NaN 和 Infinity 数值。"""

    raise ValueError("non_finite_number")


def parse_json(text: str) -> object:
    """解析 JSON 并拒绝重复键、非有限数和递归过深输入。"""

    return json.loads(
        text,
        object_pairs_hook=_reject_duplicate_keys,
        parse_constant=_reject_non_finite,
    )


def _notify(observer: Any, event: str, **fields: Any) -> None:
    """向可选观察者转发一条 llm 事件；缺失或异常时静默忽略。

    观察者只需提供 ``emit(event, **fields)`` 方法（``workflows.monitor.Journal``
    即满足）。任何异常都必须吞掉，绝不改变业务返回值。
    """

    if observer is None:
        return
    try:
        emit = getattr(observer, "emit", None)
        if callable(emit):
            emit(event, **fields)
    except Exception:
        return


def _prompt_digest(system_prompt: str) -> str:
    """返回系统提示词的稳定哈希前缀，用于关联同类请求而不泄露原文。"""

    return hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()[:12]


def _encode_png_data_url(image_png: bytes | None) -> tuple[str | None, str | None]:
    """校验 PNG 类型、签名和大小，并编码为 OpenAI-compatible data URL。"""
    if image_png is None:
        return None, None
    if not isinstance(image_png, bytes):
        return None, "llm_image_invalid"
    if len(image_png) > MAX_IMAGE_BYTES:
        return None, "llm_image_too_large"
    if len(image_png) < len(_PNG_SIGNATURE) or not image_png.startswith(_PNG_SIGNATURE):
        return None, "llm_image_invalid"
    encoded = base64.b64encode(image_png).decode("ascii")
    return f"data:image/png;base64,{encoded}", None


def _urllib_transport(
    url: str, headers: Mapping[str, str], body: bytes, timeout_s: float
) -> tuple[int, bytes]:
    """通过标准库发送一次 POST，并对响应体读取设置上限。"""

    request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            return response.status, response.read(MAX_ENVELOPE_BYTES + 1)
    except urllib.error.HTTPError as error:
        return error.code, b""


def request_json(
    settings: Settings,
    system_prompt: str,
    payload: BaseModel,
    *,
    response_schema: type[BaseModel] | None = None,
    include_task_in_input: bool = False,
    transport: Transport | None = None,
    image_png: bytes | None = None,
    observer: Any = None,
    stage: str | None = None,
    model: str | None = None,
) -> JsonCallResult:
    """发送 Pydantic 请求和可选 PNG，并返回严格解析的模型 JSON。

    ``observer`` 可选，提供 ``emit(event, **fields)``；收到
    ``llm.request``/``llm.response``/``llm.error`` 事件（模型名、耗时、HTTP/错误码、
    提示词哈希前缀、消息/图片大小）。``observer=None`` 时与既有行为完全一致。
    """

    if not isinstance(system_prompt, str) or not system_prompt.strip():
        return JsonCallResult(error_code="llm_prompt_invalid")
    config_error = validate_llm_settings(settings)
    if config_error:
        return JsonCallResult(error_code=config_error)
    selected_model = model.strip() if isinstance(model, str) and model.strip() else settings.llm_model
    timeout_s = settings.llm_timeout_s
    if (isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float))
            or not math.isfinite(timeout_s) or timeout_s <= 0):
        return JsonCallResult(error_code="llm_config_invalid")
    image_url, image_error = _encode_png_data_url(image_png)
    if image_error:
        return JsonCallResult(error_code=image_error)
    try:
        user_json = payload.model_dump_json(exclude_none=False)
        user_content: str | list[dict[str, object]] = user_json
        if image_url is not None:
            user_content = [
                {"type": "text", "text": user_json},
                {"type": "image_url", "image_url": {"url": image_url}},
            ]
        schema_prompt = system_prompt
        if response_schema is not None:
            if not isinstance(response_schema, type) or not issubclass(response_schema, BaseModel):
                return JsonCallResult(error_code="input_invalid")
            schema_json = json.dumps(
                response_schema.model_json_schema(),
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            )
            schema_prompt = (
                f"{system_prompt}\n\n"
                "响应必须严格符合下方 Pydantic 生成的 JSON Schema。所有 required 字段都必须出现；"
                "除非 schema 明确允许 null，否则不得输出 null。不得添加 schema 之外的字段。\n"
                "响应 JSON Schema：\n"
                f"{schema_json}"
            )
        if include_task_in_input:
            instruction = schema_prompt + "\n以下为本次业务输入。请按上述合同只返回一个结果 JSON。"
            if isinstance(user_content, list):
                user_content[0] = {"type": "text", "text": instruction + "\n" + user_json}
            else:
                user_content = instruction + "\n" + user_content
        request_body = json.dumps({
            "model": selected_model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": schema_prompt},
                {"role": "user", "content": user_content},
            ],
        }, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, ValidationError):
        return JsonCallResult(error_code="input_invalid")

    headers = {
        "Authorization": f"Bearer {settings.llm_api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": _USER_AGENT,
    }
    endpoint = f"{settings.llm_base_url.rstrip('/')}/chat/completions"
    image_bytes = len(image_png) if isinstance(image_png, bytes) else 0
    prompt_digest = _prompt_digest(schema_prompt)
    _notify(
        observer, "llm.request", stage=stage, model=selected_model,
        prompt_sha256_12=prompt_digest, messages_count=2, image_bytes=image_bytes,
        status="inflight",
    )
    call_started = time.monotonic()

    def _elapsed() -> float:
        """返回本次传输已用时（毫秒），供成功/失败事件共用。"""

        return round((time.monotonic() - call_started) * 1000.0, 3)

    def _error(code: str) -> JsonCallResult:
        """发送 llm.error 事件并返回稳定错误结果。"""

        _notify(
            observer, "llm.error", stage=stage, model=selected_model,
            prompt_sha256_12=prompt_digest, messages_count=2,
            image_bytes=image_bytes, error_code=code, status="error",
            duration_ms=_elapsed(),
        )
        return JsonCallResult(error_code=code)

    try:
        status, response_body = (transport or _urllib_transport)(
            endpoint, headers, request_body, float(timeout_s)
        )
    except (TimeoutError, socket.timeout):
        return _error("llm_timeout")
    except urllib.error.HTTPError:
        return _error("llm_http_error")
    except urllib.error.URLError as error:
        if isinstance(error.reason, (TimeoutError, socket.timeout)):
            return _error("llm_timeout")
        return _error("llm_transport_error")
    except Exception:
        return _error("llm_transport_error")
    if isinstance(status, bool) or not isinstance(status, int) or not isinstance(response_body, bytes):
        return _error("llm_transport_error")
    if status < 200 or status >= 300:
        return _error("llm_http_error")
    if len(response_body) > MAX_ENVELOPE_BYTES:
        return _error("llm_response_too_large")

    try:
        envelope_data = parse_json(response_body.decode("utf-8"))
    except DuplicateJsonKey:
        return _error("model_json_duplicate_key")
    except (UnicodeDecodeError, ValueError, RecursionError):
        return _error("model_json_invalid")
    try:
        envelope = _Envelope.model_validate(envelope_data)
        if not envelope.choices or not envelope.choices[0].message.content:
            return _error("model_json_invalid")
        content = envelope.choices[0].message.content
        if len(content.encode("utf-8")) > MAX_RESPONSE_BYTES:
            return _error("llm_response_too_large")
        # 部分兼容服务会给整个 JSON 加一层 Markdown 围栏。只接受完整单块。
        lines = content.strip().splitlines()
        if len(lines) >= 3 and lines[0] in {"```json", "```"} and lines[-1] == "```":
            content = "\n".join(lines[1:-1])
        decision_value = parse_json(content)
    except DuplicateJsonKey:
        return _error("model_json_duplicate_key")
    except (ValidationError, TypeError, ValueError, RecursionError):
        return _error("model_json_invalid")
    _notify(
        observer, "llm.response", stage=stage, model=selected_model,
        prompt_sha256_12=prompt_digest, messages_count=2,
        image_bytes=image_bytes, status="ok", duration_ms=_elapsed(),
    )
    return JsonCallResult(value=decision_value)


__all__ = [
    "JsonCallResult", "MAX_IMAGE_BYTES", "Transport", "parse_json", "request_json",
    "validate_llm_settings",
]
