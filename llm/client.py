"""发送受限 OpenAI-compatible JSON 请求并归一化所有外部错误。

文本调用保持原 payload；可选 PNG 输入以标准 image_url data URL 与 JSON 文本
一起放入同一条 user 消息。PNG 必须带标准签名且不超过 4 MiB。
"""

from __future__ import annotations

import base64
import json
import math
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Mapping
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, ValidationError

from config.settings import Settings

MAX_RESPONSE_BYTES = 16_384
MAX_TEXT_RESPONSE_BYTES = 160 * 1024
MAX_STREAM_BYTES = 4 * 1024 * 1024
MAX_ENVELOPE_BYTES = 256 * 1024
MAX_IMAGE_BYTES = 4 * 1024 * 1024
_MAX_JSON_NESTING = 256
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


@dataclass(frozen=True)
class TextCallResult:
    """只返回模型文本或稳定错误码，正文不进入 repr 或日志。"""

    value: str | None = field(default=None, repr=False)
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


def _validate_json_nesting(text: str) -> None:
    """在 JSON 解码前限制容器嵌套深度，避免平台相关的递归行为。"""

    depth = 0
    in_string = False
    escaped = False
    for character in text:
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            continue
        if character == '"':
            in_string = True
        elif character in "[{":
            depth += 1
            if depth > _MAX_JSON_NESTING:
                raise ValueError("json_nesting_too_deep")
        elif character in "]}" and depth:
            depth -= 1


def parse_json(text: str) -> object:
    """解析 JSON 并拒绝重复键、非有限数和递归过深输入。"""

    _validate_json_nesting(text)
    return json.loads(
        text,
        object_pairs_hook=_reject_duplicate_keys,
        parse_constant=_reject_non_finite,
    )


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
    """通过标准库发送一次 POST，并对响应体读取设置总量上限。"""

    request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            return response.status, response.read(MAX_STREAM_BYTES + 1)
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
    stage: str | None = None,
    model: str | None = None,
) -> JsonCallResult:
    """发送 Pydantic 请求和可选 PNG，并返回严格解析的模型 JSON。"""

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


    try:
        status, response_body = (transport or _urllib_transport)(
            endpoint, headers, request_body, float(timeout_s)
        )
    except (TimeoutError, socket.timeout):
        return JsonCallResult(error_code="llm_timeout")
    except urllib.error.HTTPError:
        return JsonCallResult(error_code="llm_http_error")
    except urllib.error.URLError as error:
        if isinstance(error.reason, (TimeoutError, socket.timeout)):
            return JsonCallResult(error_code="llm_timeout")
        return JsonCallResult(error_code="llm_transport_error")
    except Exception:
        return JsonCallResult(error_code="llm_transport_error")
    if isinstance(status, bool) or not isinstance(status, int) or not isinstance(response_body, bytes):
        return JsonCallResult(error_code="llm_transport_error")
    if status < 200 or status >= 300:
        return JsonCallResult(error_code="llm_http_error")
    if len(response_body) > MAX_ENVELOPE_BYTES:
        return JsonCallResult(error_code="llm_response_too_large")

    try:
        envelope_data = parse_json(response_body.decode("utf-8"))
    except DuplicateJsonKey:
        return JsonCallResult(error_code="model_json_duplicate_key")
    except (UnicodeDecodeError, ValueError, RecursionError):
        return JsonCallResult(error_code="model_json_invalid")
    try:
        envelope = _Envelope.model_validate(envelope_data)
        if not envelope.choices or not envelope.choices[0].message.content:
            return JsonCallResult(error_code="model_json_invalid")
        content = envelope.choices[0].message.content
        if len(content.encode("utf-8")) > MAX_RESPONSE_BYTES:
            return JsonCallResult(error_code="llm_response_too_large")
        # 部分兼容服务会给整个 JSON 加一层 Markdown 围栏。只接受完整单块。
        lines = content.strip().splitlines()
        if len(lines) >= 3 and lines[0] in {"```json", "```"} and lines[-1] == "```":
            content = "\n".join(lines[1:-1])
        decision_value = parse_json(content)
    except DuplicateJsonKey:
        return JsonCallResult(error_code="model_json_duplicate_key")
    except (ValidationError, TypeError, ValueError, RecursionError):
        return JsonCallResult(error_code="model_json_invalid")
    return JsonCallResult(value=decision_value)


def request_text(
    settings: Settings,
    system_prompt: str,
    user_text: str,
    *,
    transport: Transport | None = None,
    max_response_bytes: int = MAX_TEXT_RESPONSE_BYTES,
    timeout_s: float | None = None,
    stream: bool = False,
) -> TextCallResult:
    """发送纯文本请求并返回模型正文，用于输出整份页面这类非 JSON 结果。

    `stream=True` 使用 SSE 增量返回：代理对长时间无响应的普通请求会直接超时，
    流式响应在生成期间持续有字节返回，避免把正常长输出误判为失败。
    """

    if not isinstance(system_prompt, str) or not system_prompt.strip():
        return TextCallResult(error_code="llm_prompt_invalid")
    if not isinstance(user_text, str) or not user_text.strip():
        return TextCallResult(error_code="input_invalid")
    config_error = validate_llm_settings(settings)
    if config_error:
        return TextCallResult(error_code=config_error)
    timeout_s = settings.llm_timeout_s if timeout_s is None else timeout_s
    if (isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float))
            or not math.isfinite(timeout_s) or timeout_s <= 0):
        return TextCallResult(error_code="llm_config_invalid")
    body: dict[str, object] = {
        "model": settings.llm_model,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_text},
        ],
    }
    if stream:
        body["stream"] = True
    request_body = json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {settings.llm_api_key}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream" if stream else "application/json",
        "User-Agent": _USER_AGENT,
    }
    endpoint = f"{settings.llm_base_url.rstrip('/')}/chat/completions"
    try:
        status, response_body = (transport or _urllib_transport)(
            endpoint, headers, request_body, float(timeout_s)
        )
    except (TimeoutError, socket.timeout):
        return TextCallResult(error_code="llm_timeout")
    except urllib.error.HTTPError:
        return TextCallResult(error_code="llm_http_error")
    except urllib.error.URLError as error:
        if isinstance(error.reason, (TimeoutError, socket.timeout)):
            return TextCallResult(error_code="llm_timeout")
        return TextCallResult(error_code="llm_transport_error")
    except Exception:
        return TextCallResult(error_code="llm_transport_error")
    if isinstance(status, bool) or not isinstance(status, int) or not isinstance(response_body, bytes):
        return TextCallResult(error_code="llm_transport_error")
    if status < 200 or status >= 300:
        return TextCallResult(error_code="llm_http_error")
    if len(response_body) > (MAX_STREAM_BYTES if stream else MAX_ENVELOPE_BYTES):
        return TextCallResult(error_code="llm_response_too_large")
    if stream:
        content, stream_error = _read_sse_text(response_body)
        if stream_error:
            return TextCallResult(error_code=stream_error)
    else:
        try:
            envelope = _Envelope.model_validate(parse_json(response_body.decode("utf-8")))
            if not envelope.choices or not envelope.choices[0].message.content:
                return TextCallResult(error_code="model_text_invalid")
            content = envelope.choices[0].message.content
        except DuplicateJsonKey:
            return TextCallResult(error_code="model_json_duplicate_key")
        except (UnicodeDecodeError, ValidationError, TypeError, ValueError, RecursionError):
            return TextCallResult(error_code="model_json_invalid")
    if len(content.encode("utf-8")) > max_response_bytes:
        return TextCallResult(error_code="llm_response_too_large")
    # 兼容服务可能给整份文本加一层 Markdown 围栏；只剥离完整单块。
    lines = content.strip().splitlines()
    if len(lines) >= 3 and lines[0].strip().lower() in {"```html", "```"} and lines[-1].strip() == "```":
        content = "\n".join(lines[1:-1])
    return TextCallResult(value=content.strip())


def _read_sse_text(payload: bytes) -> tuple[str, str | None]:
    """把 SSE 增量合并为完整文本，只接受 data 行的 delta.content。"""

    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError:
        return "", "model_json_invalid"
    pieces: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("data:"):
            continue
        value = stripped[5:].strip()
        if value == "[DONE]":
            break
        try:
            event = parse_json(value)
        except DuplicateJsonKey:
            return "", "model_json_duplicate_key"
        except (ValueError, RecursionError):
            return "", "model_json_invalid"
        if not isinstance(event, dict):
            return "", "model_json_invalid"
        choices = event.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            continue
        delta = choices[0].get("delta")
        if isinstance(delta, dict) and isinstance(delta.get("content"), str):
            pieces.append(delta["content"])
    return "".join(pieces), None


__all__ = [
    "JsonCallResult", "MAX_IMAGE_BYTES", "MAX_TEXT_RESPONSE_BYTES", "TextCallResult", "Transport",
    "parse_json", "request_json", "request_text", "validate_llm_settings",
]
