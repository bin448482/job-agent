"""按需导出工作流接口，避免导入一种工作流时加载其他工作流依赖。"""

from importlib import import_module

__all__ = [
    "WorkflowActionResult",
    "WorkflowDecision",
    "WorkflowResult",
    "handle_unread_hr",
    "handle_unread_hr_async",
    "process_new_jobs",
    "process_new_jobs_async",
    "NewJobBatchResult",
    "run_new_job_batch",
    "run_unread_message_batch",
]

_EXPORT_MODULES = {
    "WorkflowActionResult": ".decision",
    "WorkflowDecision": ".decision",
    "WorkflowResult": ".decision",
    "handle_unread_hr": ".handlers",
    "handle_unread_hr_async": ".handlers",
    "process_new_jobs": ".handlers",
    "process_new_jobs_async": ".handlers",
    "NewJobBatchResult": ".boss.new_jobs",
    "run_new_job_batch": ".boss.new_jobs",
    "run_unread_message_batch": ".boss.unread_messages",
}


def __getattr__(name: str):
    """Load only the workflow module that owns the requested public interface."""
    module_name = _EXPORT_MODULES.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(module_name, __name__), name)
