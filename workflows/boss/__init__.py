"""按需导出 BOSS 工作流接口，隔离职位批次与 HR 语义依赖。"""

from importlib import import_module

__all__ = [
    "Evidence", "HoldingMessageResult", "HrDecision", "HrDecisionResult",
    "HumanTaskDraft", "NewJobBatchResult", "UnreadGraphHooks", "UnreadGraphState",
    "build_unread_graph", "decide_hr_intent", "generate_holding_message",
    "new_operation_id", "run_new_job_batch", "run_unread_graph",
    "run_unread_message_batch",
]

_HR_EXPORTS = {
    "Evidence", "HoldingMessageResult", "HrDecision", "HrDecisionResult",
    "HumanTaskDraft", "decide_hr_intent", "generate_holding_message",
}

_GRAPH_EXPORTS = {
    "UnreadGraphHooks", "UnreadGraphState", "build_unread_graph", "run_unread_graph",
}


def __getattr__(name: str):
    """Load HR semantic, new-jobs or graph interfaces only when requested."""
    if name in _HR_EXPORTS:
        module_name = ".hr_decision"
    elif name in {"NewJobBatchResult", "new_operation_id", "run_new_job_batch"}:
        module_name = ".new_jobs"
    elif name == "run_unread_message_batch":
        module_name = ".unread_messages"
    elif name in _GRAPH_EXPORTS:
        module_name = ".unread_graph"
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(module_name, __name__), name)
