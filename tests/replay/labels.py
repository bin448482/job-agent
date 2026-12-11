"""统一判断哪些回放帧可以承载严格业务断言。"""

from __future__ import annotations

from typing import Any


def strict_label(frame: dict[str, Any]) -> bool:
    """仅接受人工确认或已通过抽检的模型预筛帧。"""
    if frame.get("label_confidence") == "confirmed":
        return True
    return (
        frame.get("label_confidence") == "llm_screened"
        and frame.get("llm_screened_audit_passed") is True
    )
