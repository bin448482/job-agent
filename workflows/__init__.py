"""按需导出工作流接口，避免导入一种工作流时加载其他工作流依赖。"""

from importlib import import_module

__all__ = [
    "WorkflowDecision",
    "NewJobBatchResult",
    "run_new_job_batch",
    "run_unread_message_batch",
]

_EXPORT_MODULES = {
    "WorkflowDecision": ".decision",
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
