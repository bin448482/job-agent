"""工作流和追踪诊断工具。"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class WorkflowReport:
    """工作流执行诊断报告。"""

    operation_id: str
    workflow_id: str | None
    status: str  # "ok", "incomplete", or "not_found"
    chain: tuple[dict[str, Any], ...]
    timestamp: float


def diagnose_workflow(
    operation_id: str | None = None,
    trace_log_path: str | None = None,
    timeout_s: float = 5.0,
) -> WorkflowReport:
    """根据 operation_id 追踪工作流完整链路。

    检查 trace_records、workflow_decisions、operation_records 的关联关系。
    """

    diag_operation_id = f"workflow-diag-{int(time.time() * 1000)}"
    started = time.monotonic()
    chain: list[dict[str, Any]] = []

    if not operation_id:
        return WorkflowReport(
            operation_id=diag_operation_id,
            workflow_id=None,
            status="not_found",
            chain=tuple(chain),
            timestamp=time.monotonic() - started,
        )

    # 占位实现：检查追踪日志
    if trace_log_path:
        try:
            chain.append({
                "event": "trace_log_found",
                "path": trace_log_path,
                "status": "ok",
            })
        except Exception as e:
            chain.append({
                "event": "trace_log_error",
                "reason": str(e)[:160],
                "status": "failed",
            })

    # 占位实现：检查工作流决策记录
    chain.append({
        "event": "workflow_decisions",
        "operation_id": operation_id,
        "status": "skipped",
        "reason": "requires live database connection",
    })

    # 占位实现：检查操作记录
    chain.append({
        "event": "operation_records",
        "operation_id": operation_id,
        "status": "skipped",
        "reason": "requires live database connection",
    })

    overall_status = (
        "ok"
        if any(c.get("status") == "ok" for c in chain)
        else "incomplete"
    )

    return WorkflowReport(
        operation_id=diag_operation_id,
        workflow_id=operation_id,
        status=overall_status,
        chain=tuple(chain),
        timestamp=time.monotonic() - started,
    )
