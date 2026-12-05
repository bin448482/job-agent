"""导出 BOSS 专属职位批次工作流入口和报告类型。"""

from .new_jobs import NewJobBatchResult, new_operation_id, run_new_job_batch

__all__ = ["NewJobBatchResult", "new_operation_id", "run_new_job_batch"]
