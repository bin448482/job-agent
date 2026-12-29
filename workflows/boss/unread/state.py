"""定义未读 HR 图的检查点状态和共享动作常量。"""

from typing import Any, TypedDict
from workflows import records

UNREAD_GRAPH_WORKFLOW_ID = records.HR_WORKFLOW_ID
# 交换动作的入口与确认是两个独立预留步骤，各自记录 inflight 与结果。
EXCHANGE_ENTRY_TYPES = {
    "wechat": "unread_wechat_entry",
    "phone": "unread_phone_entry",
}
EXCHANGE_CONFIRM_TYPES = {
    "wechat": "unread_wechat_confirm",
    "phone": "unread_phone_confirm",
}
REPLY_INPUT_TYPE = "unread_reply_input"
REPLY_SEND_TYPE = "unread_reply_send"
# 同一会话的顶部动作记录：简历一次，微信/电话各一次入口与一次确认。
# 只有这五种记录的最新状态全部为 performed 才算该会话的顶部动作已完成。
TOP_ACTION_TYPES = (
    "unread_resume",
    "unread_wechat_entry",
    "unread_wechat_confirm",
    "unread_phone_entry",
    "unread_phone_confirm",
)
ATTACHMENT_CONTACT_CONFIRMATION = "简历已经发您了，方便的话我们可以进一步沟通。"
CONTACT_EXCHANGE_CONFIRMATION = "已同意交换联系方式，方便的话我们可以进一步沟通。"
# 恢复旧发现时这些错误表示目标已无法唯一定位，属不可恢复：放弃该发现并继续新扫描，
# 否则一次中断会让后续每一批都停在 resume_pending。
_RESUME_ABANDON_REASONS = frozenset({
    "identity_mismatch",
    "identity_unavailable",
    "identity_ambiguous",
    "pending_identity_unavailable",
})
_TOP_REVIEW_POINTS = {
    "resume": "unread_resume",
    "wechat": "unread_wechat",
    "phone": "unread_phone",
}



class UnreadGraphState(TypedDict, total=False):
    """图内可持久化的稳定编排字段；不含聊天正文、图片字节或设备句柄。"""

    workflow: str
    operation_id: str
    thread_id: str
    owner_operation_id: str
    stage: str
    resumed: bool
    finished: bool
    status: str
    reason: str | None
    terminal: str | None
    pause_reason: str | None
    foreground: str
    foreground_package: str | None
    foreground_activity: str | None
    page_kind: str
    page_snapshot_handle: str | None
    surface_action: str | None
    entry_mode: str
    abandon_reason: str | None
    target_conversation: str | None
    action_confirmation_pending: bool
    holding_recovery: bool
    pending_decision_id: int | None
    switch_attempts: int
    max_switch_attempts: int
    original_filter_active: bool | None
    current_filter_active: bool | None
    filter_control_absent: bool
    scan_direction: str
    filter_touched: bool
    filter_listing_handle: str | None
    restore_filter_listing_handle: str | None
    # 返回列表后带截图的扫描视口，供紧邻的 scan_list 一次复用打开下一会话。
    messages_listing_handle: str | None
    # 扫描选中的候选列表视口，供 open_capture 复用打开、跳过动作层整页重读。
    candidate_listing_handle: str | None
    coverage_unproven: bool
    seen_viewports: list[str]
    observed_rows: list[str]
    handled: list[str]
    candidate: dict[str, Any] | None
    conversation_attempts: int
    max_conversations: int | None
    target: dict[str, Any] | None
    observation_key: str | None
    capture_key: str | None
    conversation_key: str | None
    capture_result: str | None
    capture_frame_ref: str | None
    capture_handle: str | None
    capture_review_result: dict[str, Any] | None
    hr_decision_result: dict[str, Any] | None
    top_authorized: bool
    top_entry_result: dict[str, Any] | None
    top_entry_confirmed: bool
    # 同一会话五种顶部动作记录已全部 performed 时直接进入文本回复，零帧零模型。
    top_actions_settled: bool
    # 并行分支因无法纯本地复用采集帧而把顶部联合审核推迟给串行节点。
    top_entry_parallel_deferred: bool
    inbound_keys: list[str]
    target_message_key: str | None
    decision_saved: bool
    skip_top_actions: bool
    role_fit: str | None
    response_mode: str | None
    intent: str | None
    rejected_delete_continue: bool
    rejected_delete_result: str | None
    reply_text_present: bool
    resume_state: str | None
    wechat_state: str | None
    phone_state: str | None
    reply_state: str | None
    pending_finish_result: str | None
    finish_leave_open: bool
    recover_stage: str | None
    recover_expected_page: str | None
    recover_reason: str | None
    recover_target_stage: str | None
    recover_device_failure: dict[str, Any] | None
    counts: dict[str, int]
    action_counts: dict[str, int]
    final_page: str


__all__ = [name for name in globals() if not name.startswith("__")]
