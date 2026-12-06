"""导出 BOSS 职位批次和 HR 语义建议入口及结果类型。"""

from .hr_decision import (
    Evidence,
    HoldingMessageResult,
    HrDecision,
    HrDecisionResult,
    HumanTaskDraft,
    decide_hr_intent,
    generate_holding_message,
)
from .new_jobs import NewJobBatchResult, new_operation_id, run_new_job_batch

__all__ = [
    "Evidence", "HoldingMessageResult", "HrDecision", "HrDecisionResult",
    "HumanTaskDraft", "NewJobBatchResult", "decide_hr_intent",
    "generate_holding_message", "new_operation_id", "run_new_job_batch",
]
