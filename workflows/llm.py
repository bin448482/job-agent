"""从本机画像或通用默认句取得固定招呼文案，不请求模型。"""

from __future__ import annotations

from llm.schemas import Profile

DEFAULT_GREETING = "您好，我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通。项目实现：https://github.com/bin448482/job-agent"


def compose_greeting(profile: Profile | None = None) -> str:
    """返回画像覆盖的招呼文案；未配置画像或画像缺失时使用通用默认句。"""

    if profile is not None and profile.new_job_greeting:
        return profile.new_job_greeting.strip()
    return DEFAULT_GREETING


__all__ = ["DEFAULT_GREETING", "compose_greeting"]
