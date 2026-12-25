"""调用模型把已算好的市场统计摘要渲染为完整、自包含的 HTML 页面。"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from config.settings import Settings

from .client import request_text
from .preflight import prompt_path, validate_prompt_file

_MIN_HTML_TIMEOUT_S = 180.0


def _html_timeout(settings: Settings) -> float:
    """页面生成输出远大于 JSON 抽取，超时至少 180 秒；配置更大时以配置为准。"""

    configured = settings.llm_timeout_s
    if (isinstance(configured, bool) or not isinstance(configured, (int, float))
            or not math.isfinite(configured)):
        return _MIN_HTML_TIMEOUT_S
    return max(_MIN_HTML_TIMEOUT_S, float(configured))


@dataclass(frozen=True)
class MarketHtmlResult:
    """返回模型生成的页面源码或稳定错误码，不保留摘要与正文副本。"""

    html: str | None = None
    error_code: str | None = None


def generate_market_html(
    settings: Settings,
    brief: Mapping[str, Any],
    *,
    transport: Any = None,
    prompt_dir: str | Path | None = None,
) -> MarketHtmlResult:
    """把统计摘要交给模型生成页面；只返回源码或稳定错误码。"""

    prompt = validate_prompt_file(prompt_path("market_html", prompt_dir))
    if not prompt.valid:
        return MarketHtmlResult(error_code=prompt.error_code or "llm_prompt_invalid")
    if not isinstance(brief, Mapping) or not brief:
        return MarketHtmlResult(error_code="input_invalid")
    try:
        payload = json.dumps(brief, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError):
        return MarketHtmlResult(error_code="input_invalid")
    call = request_text(settings, prompt.text or "", "本次统计摘要如下：\n" + payload,
                        transport=transport, timeout_s=_html_timeout(settings), stream=True)
    if call.error_code:
        return MarketHtmlResult(error_code=call.error_code)
    if not call.value:
        return MarketHtmlResult(error_code="market_html_empty")
    return MarketHtmlResult(html=call.value)


__all__ = ["MarketHtmlResult", "generate_market_html"]
