"""提供 CLI 与 Orca worker 可复用的求职工作流入口。"""

from collections.abc import Iterable, Mapping
from typing import Any

from .decision import (
    ActionFactory,
    WorkflowDatabase,
    WorkflowDecision,
    WorkflowResult,
    run_workflow,
    run_workflow_async,
)


def handle_unread_hr(
    decisions: Iterable[WorkflowDecision | Mapping[str, Any]],
    *,
    actions_factory: ActionFactory,
    database_adapter: WorkflowDatabase,
) -> WorkflowResult:
    """按外部决定处理未读 HR 消息，并返回执行和审计状态。"""
    return run_workflow(
        "unread_hr",
        decisions,
        actions_factory=actions_factory,
        database_adapter=database_adapter,
    )


def process_new_jobs(
    decisions: Iterable[WorkflowDecision | Mapping[str, Any]],
    *,
    actions_factory: ActionFactory,
    database_adapter: WorkflowDatabase,
) -> WorkflowResult:
    """按外部决定处理新职位，并返回执行和审计状态。"""
    return run_workflow(
        "new_jobs",
        decisions,
        actions_factory=actions_factory,
        database_adapter=database_adapter,
    )


async def handle_unread_hr_async(
    decisions: Iterable[WorkflowDecision | Mapping[str, Any]],
    *,
    actions_factory: ActionFactory,
    database_adapter: WorkflowDatabase,
) -> WorkflowResult:
    """异步处理未读 HR 消息，支持异步动作和数据库适配器。"""
    return await run_workflow_async(
        "unread_hr",
        decisions,
        actions_factory=actions_factory,
        database_adapter=database_adapter,
    )


async def process_new_jobs_async(
    decisions: Iterable[WorkflowDecision | Mapping[str, Any]],
    *,
    actions_factory: ActionFactory,
    database_adapter: WorkflowDatabase,
) -> WorkflowResult:
    """异步处理新职位，支持异步动作和数据库适配器。"""
    return await run_workflow_async(
        "new_jobs",
        decisions,
        actions_factory=actions_factory,
        database_adapter=database_adapter,
    )
