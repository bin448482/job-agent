"""未读非 completed 结果的纯分类规则，供 auto 调度与 supervisor 共用。

分类只依赖脱敏的结果状态/原因码，不读设备、数据库、聊天正文或模型输出：

- ``A``：系统/执行层面的临时问题，可在同轮有界重试（如列表覆盖未证明、
  滚动无进展、设备忙、视觉/恢复取证不可用、确定无副作用的未完成动作等）。
- ``B``：意图识别/人工判断问题，不重试；跳过并进入 Inbox 待人工审核。
- ``C``：无法明确归类或需要用户确认的判断/环境问题，不重试，写待审核并停机。
- ``unknown``：结果未知或可能已有副作用，保持隔离、只读且不重放，同时非静默。
- ``device``：设备断开/离线/未授权，直接非静默停机。
"""

from __future__ import annotations

CATEGORY_RETRYABLE = "A"
CATEGORY_REVIEW = "B"
CATEGORY_USER_CONFIRM = "C"
CATEGORY_UNKNOWN = "unknown"
CATEGORY_DEVICE = "device"

# 设备底层错误码（ADB/动作层透传）：属执行层故障，可同轮有界重试。
DEVICE_EXECUTION_ERROR_REASONS = frozenset({
    "timeout",
    "adb_unavailable",
    "command_failed",
    "invalid_output",
})

# 设备断开/离线/未授权：非静默停机，等待用户重连后确认。
DEVICE_DISCONNECT_REASONS = frozenset({
    "device_disconnected",
    "device_offline",
    "device_unauthorized",
})

# 系统/执行层可重试原因码（A）。
RETRYABLE_REASONS = frozenset({
    # 列表覆盖 / 滚动 / 预算
    "list_coverage_unproven",
    "list_scroll_no_progress",
    "unread_budget_exhausted",
    # 前台 / 导航 / 识页 / 筛选恢复
    "foreground_unavailable",
    "foreground_unknown",
    "foreground_switch_exhausted",
    "foreground_switch_failed",
    "page_identify_unavailable",
    "messages_navigation_unconfirmed",
    "filter_restore_unconfirmed",
    "return_to_messages_unconfirmed",
    # 视觉 / 证据 / 恢复
    "visual_frame_unavailable",
    "visual_review_unavailable",
    "visual_review_record_failed",
    "chat_open_visual_invalid",
    "capture_visual_invalid",
    "top_entries_visual_invalid",
    "top_entries_visual_unavailable",
    "recovery_evidence_unavailable",
    "recovery_evidence_failed",
    "recovery_page_changed",
    "recovery_page_invalid",
    "recovery_plan_no_action",
    "recovery_failed",
    # 确定无副作用的未完成动作
    "resume_not_performed",
    "wechat_not_performed",
    "phone_not_performed",
    "reply_send_not_performed",
    "reply_not_performed",
    "rejected_delete_not_performed",
    # 本地记录 / 台账 / 锁
    "captured_context_unavailable",
    "hr_decision_record_missing",
    "capture_record_unavailable",
    "graph_action_record_failed",
    "unknown_action_followup_record_failed",
    "unread_discovery_update_failed",
    "resume_abandon_failed",
    "checkpoint_write_failed",
    "rejected_delete_audit_failed",
    "reservation_active",
    # 设备/资源忙（串行锁）：可等待后有界重试
    "device_busy",
}) | DEVICE_EXECUTION_ERROR_REASONS

# 意图识别 / 人工判断问题（B）：不重试，跳过并进入 Inbox 待审核。
REVIEW_REASONS = frozenset({
    "conversation_required",
    "conversation_ref_unavailable",
    "conversation_identity_ambiguous",
    "conversation_identity_unavailable",
    "candidate_identity_unavailable",
    "reply_target_mismatch",
    "identity_mismatch",
    "identity_unavailable",
    "identity_ambiguous",
    "pending_target_unavailable",
    "unresolved_discovery_requires_reconciliation",
    "unread_items_pending",
    "rejected_delete_skipped",
    "skipped_identity_unresolved",
    # 采集结果本身需要人工复核
    "no_inbound_evidence",
    "duplicate_message_identity",
})

# 不确定 / 需用户确认（C）：不重试，写待审核并停机。
USER_CONFIRM_REASONS = frozenset({
    # 筛选 / 视觉审核未确认
    "filter_state_unavailable",
    "unread_filter_unconfirmed",
    "filter_visual_not_confirmed",
    "filter_restore_visual_unconfirmed",
    "chat_open_not_confirmed",
    "capture_visual_not_confirmed",
    "top_entries_not_confirmed",
    # 顶部动作结果不可判定 / 非预期弹窗
    "resume_undetermined",
    "wechat_undetermined",
    "phone_undetermined",
    "wechat_dialog_unexpected",
    "phone_dialog_unexpected",
    # 模型判断不可用 / 响应非法 / 草稿与输入审核
    "hr_decision_unavailable",
    "hr_response_mode_invalid",
    "reply_text_unavailable",
    "reply_input_review_hold",
    "reply_input_unknown",
    "reply_send_unknown",
    "reply_already_reserved",
    "capture_needs_review",
    # 拒绝删除待人工核对 / 未授权
    "rejected_delete_inflight_review_required",
    "rejected_delete_unknown_page_unconfirmed",
    "rejected_delete_unknown_filter_unconfirmed",
    "rejected_delete_not_authorized",
    # 范围受限 / 重试无意义
    "conversation_limit_reached",
    "preexisting_filter_scope_limited",
    "reply_authorization_missing",
    # 输入/页面/目标歧义
    "input_review_rejected",
    "draft_present",
    "input_text_unconfirmed",
    "send_control_unavailable",
    "latest_inbound_unavailable",
    "target_unavailable",
    "filter_option_unavailable",
    "invalid_page",
    "unsupported_page",
    "navigation_not_confirmed",
    # 会话审核保留待核对
    "conversation_review_required",
    "capture_review_pending",
    "top_entry_joint_hold",
    "top_entry_unconfirmed",
    "top_entry_confirm_unavailable",
}) | DEVICE_DISCONNECT_REASONS

# 配置 / 环境 / 前置检查失败：重试不会自愈，交用户修复（C），不应当 unknown 隔离。
CONFIG_PREFLIGHT_REASONS = frozenset({
    "preflight_failed",
    "preflight_unavailable",
    "profile_invalid",
    "database_unavailable",
    "database_schema_invalid",
    "workflow_setup_failed",
    "serial_required",
    "max_seconds_invalid",
    "max_conversations_invalid",
    "settings_invalid",
    "config_error",
    "db_unavailable",
})

USER_CONFIRM_REASONS |= CONFIG_PREFLIGHT_REASONS


def classify_unread_reason(
    reason: str | None, *, status: str = "partial",
) -> str:
    """按结果状态与原因码给出 A/B/C/unknown/device 分类。

    优先使用明确原因码集合；配置/前置失败即使发生在 failed 也归 C，避免把
    用户可修复的环境问题当成业务 unknown 隔离。未列出的原因默认归 C（需用户
    审核），不擅自重试或静默完成。
    """

    code = str(reason or "")
    if status == "completed":
        return "completed"
    if status == "device_disconnected" or code in DEVICE_DISCONNECT_REASONS:
        return CATEGORY_DEVICE
    if status == "unknown":
        return CATEGORY_UNKNOWN
    if code in RETRYABLE_REASONS or status == "blocked":
        return CATEGORY_RETRYABLE
    if code in REVIEW_REASONS:
        return CATEGORY_REVIEW
    if code in CONFIG_PREFLIGHT_REASONS:
        return CATEGORY_USER_CONFIRM
    if code in USER_CONFIRM_REASONS:
        return CATEGORY_USER_CONFIRM
    if status == "failed":
        # 不在配置/前置名单内的未捕获异常保守当 unknown，保留隔离不重放。
        return CATEGORY_UNKNOWN
    return CATEGORY_USER_CONFIRM


def needs_retry(category: str) -> bool:
    """A 类可同轮有界重试；其余分类不重试。"""

    return category == CATEGORY_RETRYABLE


def needs_review(category: str) -> bool:
    """B/C/unknown/device 都需要非静默地向用户报告或写入待审核。"""

    return category in {
        CATEGORY_REVIEW, CATEGORY_USER_CONFIRM, CATEGORY_UNKNOWN, CATEGORY_DEVICE,
    }
