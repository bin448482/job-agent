"""保留现有配置校验入口，返回用户指定的智能体招呼，不请求模型。"""

from __future__ import annotations

from urllib.parse import urlsplit

from config.settings import Settings

FIXED_GREETING = "您好，我是求职智能体，代为与您沟通，更多信息见 www.miidea.top"


class LLMError(Exception):
    """提供不包含配置凭据的兼容错误原因。"""

    def __init__(self, reason: str) -> None:
        """只保存稳定原因码。"""
        self.reason = reason
        super().__init__(reason)


def validate_llm_settings(settings: Settings) -> None:
    """按用户要求保留现有配置校验，但不发起任何网络请求。"""
    if not settings.llm_base_url or not settings.llm_model or not settings.llm_api_key:
        raise LLMError("llm_config_missing")
    parsed = urlsplit(settings.llm_base_url)
    if (parsed.scheme not in {"http", "https"} or not parsed.netloc
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise LLMError("llm_config_invalid")


def compose_greeting(job: object, settings: Settings, *, timeout_s: float | None = None) -> str:
    """兼容原调用签名，校验配置后返回固定智能体身份与个人站点文案。"""
    validate_llm_settings(settings)
    return FIXED_GREETING
