"""维护未读工作流可恢复断点，只保存稳定键、状态和证据引用。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from actions.boss.messages import ConversationRef

from workflows import records
from workflows.context import RunContext


def target_payload(ref: ConversationRef | None) -> dict[str, Any] | None:
    """把目标会话转换为可持久化的身份字段，不包含消息正文或坐标。"""

    if ref is None:
        return None
    return {
        "message_id": ref.message_id,
        "contact": ref.contact,
        "company": ref.company,
        "job": ref.job,
        "locator": ref.locator,
        "identity_ambiguous": ref.identity_ambiguous,
    }


def _resume_fields(previous: dict[str, Any] | None) -> dict[str, Any]:
    """提取上次断点中可安全续接的稳定字段，不复制证据内容。"""

    if not previous:
        return {}
    keys = (
        "target", "observation_key", "conversation_key", "pending_decision_id",
        "capture_key", "last_confirmed_action", "action_index", "recovery_attempts",
        "recovery_actions_executed", "recovery_action_index", "recovery_inflight",
        "page_kind", "foreground_activity", "identity_summary",
        "anti_fraud_modal_dismissed",
        "original_filter_active", "current_filter_active", "filter_touched",
        "evidence_ref", "side_effect_state", "target_message_key",
    )
    return {
        key: previous[key]
        for key in keys
        if key in previous and previous[key] is not None
    }


@dataclass
class CheckpointStore:
    """在每次阶段变化后持久化一份可跨进程恢复的断点摘要。"""

    ctx: RunContext
    previous: dict[str, Any] | None = None
    state: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """把上次断点的续接信息标记为本次运行的初始状态。"""

        self.state.update(_resume_fields(self.previous))
        if self.previous:
            self.state["resumed_from"] = self.previous.get("operation_id")
            self.state["resumed_stage"] = self.previous.get("stage")

    def update(self, stage: str, **fields: Any) -> None:
        """合并当前阶段字段并写入最新断点，数据库失败按记录错误处理。"""

        if not isinstance(stage, str) or not stage.strip():
            raise records.RecordError("hr_checkpoint_stage_invalid")
        self.state.update({key: value for key, value in fields.items() if value is not None})
        self.state["stage"] = stage
        self.state["recovery_attempts"] = int(self.state.get("recovery_attempts") or 0)
        self.state["action_index"] = int(self.state.get("action_index") or 0)
        records.save_unread_checkpoint(self.ctx, self.state, state="open")

    def resolve(self, reason: str | None = None) -> None:
        """正常结束后关闭当前断点，保留历史记录供审计。"""

        records.resolve_unread_checkpoint(self.ctx, reason=reason)

    def summary(self) -> dict[str, Any]:
        """返回可写入 CLI 结果的脱敏断点摘要。"""

        keys = (
            "resumed_from", "resumed_stage", "stage", "recovery_attempts",
            "recovery_actions_executed", "recovery_action_index", "recovery_inflight",
            "action_index", "last_confirmed_action", "page_kind", "foreground_activity",
            "identity_summary", "original_filter_active", "current_filter_active",
            "filter_touched", "evidence_ref", "side_effect_state", "pause_reason",
            "observation_key", "conversation_key", "pending_decision_id", "capture_key",
        )
        summary = {key: self.state[key] for key in keys if key in self.state}
        summary["target_present"] = self.state.get("target") is not None
        return summary


__all__ = ["CheckpointStore", "target_payload"]
