"""提供未读图顶部动作的预留、审计与 unknown 跟进节点方法。"""

from __future__ import annotations

from typing import Any

from actions.boss.messages import ConversationRef
from actions.device.trace import trace_unavailable_marker
from workflows import records

from .helpers import target_payload
from .nodes_actions_helpers import top_action_unknown_result
from .state import TOP_ACTION_TYPES, UNREAD_GRAPH_WORKFLOW_ID, UnreadGraphState


class _UnreadGraphActionRecords:
    """保存未读图顶部动作的派发、核销和待办记录操作。"""

    def _latest(
        self, action_type: str, conversation_key: str, *,
        scope: str | None = None, any_scope: bool = False,
    ) -> records.GraphActionLease | None:
        """按目标会话+动作类型（可选作用域）读取当前根 operation 的最新记录。"""

        return records.latest_root_graph_action(
            self.r.ctx.connection,
            workflow_id=UNREAD_GRAPH_WORKFLOW_ID,
            operation_id=self.r.ctx.operation_id,
            action_type=action_type,
            subject_key=conversation_key,
            scope=scope,
            any_scope=any_scope,
        )

    def _top_actions_settled(self, conversation_key: str) -> bool:
        """只读判断该会话五种顶部动作记录是否都已 performed。

        只按业务库记录判定，不读设备或模型；连接缺失或记录读取失败时返回 False，
        由调用方回退到原有联合审核/动作去重路径。
        """

        connection = getattr(self.r.ctx, "connection", None)
        if connection is None:
            return False
        try:
            states = records.latest_graph_action_states(
                connection,
                workflow_id=UNREAD_GRAPH_WORKFLOW_ID,
                subject_type="conversation",
                subject_key=conversation_key,
            )
        except records.RecordError:
            return False
        return all(
            states.get(action_type) == "performed" for action_type in TOP_ACTION_TYPES
        )

    def _reserve(
        self, action_type: str, conversation_key: str, ref: ConversationRef,
        *, subject_type: str = "conversation", subject_key: str | None = None,
        scope: str | None = None,
    ) -> records.GraphActionLease:
        """原子预留一个具体动作步骤；活跃持有者只返回无执行权。"""

        lease = records.reserve_graph_action(
            self.r.ctx,
            workflow_id=UNREAD_GRAPH_WORKFLOW_ID,
            action_type=action_type,
            subject_type=subject_type,
            subject_key=subject_key or conversation_key,
            payload={"target": dict(target_payload(ref) or {}), "page_kind": "chat"},
            scope=scope,
        )
        return self._track_graph_action_lease(lease)

    def _record_graph(
        self, lease: records.GraphActionLease, result: str, conversation_key: str,
        evidence: dict[str, Any], *, observed: bool,
        device_operation_id: str | None = None,
        device_trace: dict[str, Any] | None = None,
    ) -> bool:
        """写入具体动作步骤结果；失败时暂停，绝不把未记录当成功继续。

        ``device_operation_id`` 与 ``device_trace`` 仅在调用方提供时写入决策 JSON 的
        顶层，缺省时不写该键，也从不写 null。失败/未完成结果在 trace 不可用时自动
        补上 ``device_trace`` 标记。
        """

        if device_trace is None and result != "performed":
            device_trace = trace_unavailable_marker(
                getattr(getattr(self.r.actions, "device", None), "trace", None)
            )
        try:
            records.record_graph_action_result(
                self.r.ctx, lease.decision_id, result,
                workflow_id=UNREAD_GRAPH_WORKFLOW_ID,
                subject_key=conversation_key,
                evidence=evidence,
                observed=observed,
                device_operation_id=device_operation_id,
                device_trace=device_trace,
            )
        except records.RecordError:
            self._set_pause("graph_action_record_failed")
            return False
        finally:
            if lease.hold is not None:
                release = getattr(lease.hold, "release", None)
                if callable(release):
                    release()
        return True

    def _ensure_unknown_followup(
        self, conversation_key: str, message_key: str, action_type: str,
        reason_code: str, evidence_ref: str | None = None,
    ) -> None:
        """把 unknown 外部动作幂等登记为 Inbox 人工核对待办。"""

        if self.r.ctx.connection is None:
            return
        try:
            records.save_unknown_action_followup(
                self.r.ctx, conversation_key=conversation_key, message_key=message_key,
                action_type=action_type, reason_code=reason_code, evidence_ref=evidence_ref,
            )
        except records.RecordError:
            self._set_pause("unknown_action_followup_record_failed")

    def _unknown_action_result(
        self, state: UnreadGraphState, conversation_key: str,
        kind: str, action_type: str,
    ) -> dict[str, Any]:
        """登记 unknown 待办并返回跳过会话的 unknown 结果。"""

        message_key = state.get("target_message_key")
        if isinstance(message_key, str):
            self._ensure_unknown_followup(
                conversation_key, message_key, action_type, "unknown_action",
                self.r.ui_recovery.last_evidence_ref,
            )
        return top_action_unknown_result(kind)
