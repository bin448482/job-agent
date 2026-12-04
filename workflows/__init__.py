"""导出工作流结果类型、决定类型和常用工作流入口。"""

from .decision import WorkflowActionResult, WorkflowDecision, WorkflowResult
from .handlers import (
    handle_unread_hr,
    handle_unread_hr_async,
    process_new_jobs,
    process_new_jobs_async,
)

__all__ = [
    "WorkflowActionResult",
    "WorkflowDecision",
    "WorkflowResult",
    "handle_unread_hr",
    "handle_unread_hr_async",
    "process_new_jobs",
    "process_new_jobs_async",
]
