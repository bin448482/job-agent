"""定义工作流审计决定的值对象与字段校验。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4


@dataclass(frozen=True, slots=True)
class WorkflowDecision:
    """描述工作流审计的动作决定、参数和授权结论。"""

    action: str
    authorized: bool
    parameters: Mapping[str, Any] = field(default_factory=dict)
    decision_id: str = field(default_factory=lambda: uuid4().hex)
    reason: str | None = None

    def __post_init__(self) -> None:
        """校验决定边界字段，并复制参数映射以隔离调用方后续修改。"""
        if not isinstance(self.action, str) or not self.action.strip():
            raise ValueError("decision action must be a non-empty string")
        if type(self.authorized) is not bool:
            raise ValueError("decision authorized must be a boolean")
        if not isinstance(self.parameters, Mapping):
            raise ValueError("decision parameters must be a mapping")
        if not isinstance(self.decision_id, str) or not self.decision_id.strip():
            raise ValueError("decision_id must be a non-empty string")
        if self.reason is not None and not isinstance(self.reason, str):
            raise ValueError("decision reason must be a string or None")
        object.__setattr__(self, "parameters", dict(self.parameters))
