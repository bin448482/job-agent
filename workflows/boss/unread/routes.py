"""定义未读 HR 图各阶段的纯状态路由。"""

from .helpers import *

def _route_after_admission(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    return "finalize" if state.get("terminal") else "read_foreground"

def _route_after_foreground(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    if state.get("terminal"):
        return "finalize"
    return {"boss": "identify_page", "other": "switch_app"}.get(
        str(state.get("foreground")), "finalize"
    )

def _route_after_switch(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    if state.get("terminal"):
        return "finalize"
    return "identify_page" if state.get("foreground") == "boss" else "finalize"

def _route_after_identify(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    if state.get("terminal"):
        return "finalize"
    if state.get("target_conversation"):
        return "load_target"
    if state.get("page_kind") == "dialog" and state.get("surface_action"):
        return {
            "resume": "resume_action",
            "wechat": "wechat_action",
            "phone": "phone_action",
        }[str(state["surface_action"])]
    if state.get("entry_mode") == "resume" and state.get("page_kind") == "chat":
        return "resume_pending"
    return "open_messages"

def _route_after_messages(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    if state.get("terminal"):
        return "finalize"
    if state.get("entry_mode") == "resume":
        if state.get("original_filter_active") is False and state.get("filter_touched"):
            return "restore_pending_filter"
        return "resume_pending"
    return "apply_filter"

def _route_after_filter(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    if state.get("terminal"):
        return "finalize"
    if state.get("entry_mode") == "resume" and isinstance(
        state.get("pending_decision_id"), int
    ):
        return "resume_pending"
    return "scan_list"

def _route_after_scan(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    if state.get("terminal"):
        return "finalize"
    if state.get("stage") == "filter_reappeared":
        return "apply_filter"
    if isinstance(state.get("candidate"), dict):
        return "open_capture"
    if (
        state.get("coverage_unproven")
        or state.get("stage") in {"list_exhausted", "conversation_limit", "list_coverage_unproven"}
    ):
        return "restore_filter"
    return "scroll_list"

def _route_after_scroll(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    if state.get("terminal"):
        return "finalize"
    if state.get("coverage_unproven"):
        return "restore_filter"
    if state.get("stage") == "list_exhausted":
        return "restore_filter"
    return "scan_list"

def _route_after_capture(state: UnreadGraphState) -> str | list[str]:
    """条件边路由：采集完成后同一 superstep 并行启动只读分支。

    上下文审核、HR 意图推理与顶部入口联合审核三条只读分支并行；顶部入口分支在
    未授权或采集不可判定时为零动作跳过，故始终纳入扇出以保证静态汇合边可满足。
    """

    if state.get("terminal"):
        return "finalize"
    if state.get("recover_stage"):
        return "recover"
    result = state.get("capture_result")
    if result in {"performed", "needs_review"}:
        # 阶段 B：上下文视觉审核、HR 意图推理与顶部入口联合审核同一 superstep 并行只读，
        # 汇合后再由串行节点统一写业务事实；含仅需部分快照的 needs_review。
        return ["review_context_frame", "infer_hr_intent", "review_top_entries_parallel"]
    if result == "reply_reconcile":
        return "reply"
    if result == "already_answered":
        return "finish_conversation"
    return "finalize"

def _route_after_resume_capture(state: UnreadGraphState) -> str:
    """条件边路由：旧 pending 续接路径仍直接进入语义判断节点。"""

    if state.get("terminal"):
        return "finalize"
    if state.get("stage") == "resume_abandoned":
        # 旧目标已无法唯一定位：放弃该发现后回到全新扫描入口。
        return "open_messages"
    if state.get("recover_stage"):
        return "recover"
    result = state.get("capture_result")
    if result == "performed":
        return "decide"
    if result == "reply_reconcile":
        return "reply"
    if result == "already_answered":
        return "finish_conversation"
    return "finalize"

def _route_after_merge(state: UnreadGraphState) -> str:
    """条件边路由：汇合校验后进入串行持久化，或按暂停原因收尾。"""

    if state.get("terminal"):
        return "finalize"
    if state.get("recover_stage"):
        return "recover"
    if state.get("stage") == "merge_recompute":
        # 分支在无业务库句柄的工作线程中运行：回主线程按已存快照串行补算。
        return "infer_hr_intent_serial"
    if state.get("stage") == "merge_audit_capture":
        # 采集审核失败：先由串行节点落定向审计记录，再按原原因暂停。
        return "audit_capture_failure"
    return "persist_conversation_results"

def _route_after_serial_intent(state: UnreadGraphState) -> str:
    """条件边路由：串行补算 HR 意图后回汇合节点复检。"""

    if state.get("terminal"):
        return "finalize"
    if state.get("recover_stage"):
        return "recover"
    if state.get("preserve_pending"):
        return "finish_conversation"
    return "merge_conversation_results"

def _route_after_persist(state: UnreadGraphState) -> str:
    """条件边路由：串行持久化后按已保存的决定推进业务顺序。"""

    if state.get("terminal"):
        return "finalize"
    if state.get("recover_stage"):
        return "recover"
    if state.get("stage") == "target_captured":
        # 采集结果本身不可判断：保留观察与部分快照并记 needs_review，回列表继续扫描。
        return "finish_conversation"
    return _route_after_decide(state)

def _route_after_decide(state: UnreadGraphState) -> str:
    """条件边路由：决定保存后先做一次顶部联合审核，再由三个串行动作消费。

    ``skip_top_actions`` 为真时（例如岗位薪资区间上限低于本机底线）直接进入文本
    回复，即便三入口全部授权也不进入联合审核或任何顶部动作节点。
    """
    if state.get("terminal"):
        return "finalize"
    if state.get("recover_stage"):
        return "recover"
    if not state.get("decision_saved"):
        return "finish_conversation"
    if state.get("intent") == "rejected":
        # 明确拒绝：进入独立的手机端删除分支；未授权时该分支回落到原拒绝路径。
        return "rejected_delete"
    if state.get("skip_top_actions") or not _top_actions_allowed(state):
        return "reply"
    return "review_top_entries"

def _route_after_rejected_delete(state: UnreadGraphState) -> str:
    """条件边路由：拒绝删除后按结果进入恢复、继续扫描或原拒绝回复路径。"""
    if state.get("terminal"):
        return "finalize"
    if state.get("recover_stage"):
        return "recover"
    if state.get("rejected_delete_continue"):
        if state.get("target_conversation"):
            return "finalize"
        return "scan_list"
    return "reply"

def _route_after_top_entries(state: UnreadGraphState) -> str:
    """条件边路由：联合审核后进入首个顶部动作；审核失败已暂停则直接收尾。"""
    if state.get("terminal"):
        return "finalize"
    if state.get("recover_stage"):
        return "recover"
    if state.get("top_actions_settled") is True:
        # 五种顶部动作记录都已完成：跳过全部顶部节点，直接进入文本回复。
        return "reply"
    if state.get("skip_conversation"):
        return "finish_conversation"
    if state.get("skip_top_actions") or not _top_actions_allowed(state):
        return "reply"
    return "resume_action"

def _route_after_action(state: UnreadGraphState, kind: str) -> str:
    """条件边路由：顶部动作后按顺序进入下一动作或回复。"""
    if state.get("terminal"):
        return "finalize"
    if state.get("recover_stage"):
        return "recover"
    if state.get("skip_conversation"):
        return "finish_conversation"
    if state.get("skip_top_actions") or not _top_actions_allowed(state):
        return "reply"
    if kind == "phone" and state.get("top_authorized"):
        return "confirm_top_entries"
    return {
        "resume": "wechat_action",
        "wechat": "phone_action",
        "phone": "reply",
    }[kind]

def _route_after_top_confirm(state: UnreadGraphState) -> str:
    """最终确认失败只记录并继续回复；只有终止或恢复才改道。"""

    if state.get("terminal"):
        return "finalize"
    if state.get("recover_stage"):
        return "recover"
    if state.get("skip_conversation"):
        return "finish_conversation"
    if state.get("skip_top_actions") or not _top_actions_allowed(state):
        return "reply"
    return "reply"

def _route_after_reply(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    if state.get("terminal"):
        return "finalize"
    if state.get("recover_stage"):
        return "recover"
    if state.get("skip_conversation"):
        return "finish_conversation"
    if state.get("reply_state") == "new_inbound_captured":
        return "decide"
    return "finish_conversation"

def _route_after_finish(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    return "finalize" if state.get("terminal") or state.get("target_conversation") else "return_list"

def _route_after_return(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    if state.get("terminal"):
        return "finalize"
    if state.get("stage") == "conversation_limit":
        return "restore_filter"
    if state.get("original_filter_active") is False and state.get("current_filter_active") is False:
        return "apply_filter"
    return "scan_list"

def _route_after_restore(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    return "finalize"

def _route_after_recover(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    if state.get("terminal"):
        return "finalize"
    return state.get("recover_target_stage") or "scan_list"


__all__ = ['_route_after_admission', '_route_after_foreground', '_route_after_switch', '_route_after_identify', '_route_after_messages', '_route_after_filter', '_route_after_scan', '_route_after_scroll', '_route_after_capture', '_route_after_resume_capture', '_route_after_merge', '_route_after_serial_intent', '_route_after_persist', '_route_after_decide', '_route_after_rejected_delete', '_route_after_top_entries', '_route_after_action', '_route_after_top_confirm', '_route_after_reply', '_route_after_finish', '_route_after_return', '_route_after_restore', '_route_after_recover']
