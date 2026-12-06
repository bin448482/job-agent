"""执行 BOSS 新职位批次 CLI，并只输出不含正文的单行 JSON。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from actions.boss import BossActions
from config.settings import Settings
from database.queries import open_db
from device import AndroidAdbDevice, TraceContext
from workflows.boss.new_jobs import new_operation_id, run_new_job_batch
from workflows.context import RunContext
from workflows.llm import LLMError, compose_greeting, validate_llm_settings


def new_jobs_command(args: object) -> int:
    """校验 LLM 配置后创建设备 facade 并运行一次新职位批次。"""

    settings: Settings = getattr(args, "settings")
    operation_id = new_operation_id()
    max_seconds = getattr(args, "max_seconds")
    if isinstance(max_seconds, bool) or not isinstance(max_seconds, int) or max_seconds <= 0:
        return _emit({
            "operation_id": operation_id,
            "workflow": "new_jobs",
            "status": "failed",
            "reason": "max_seconds_invalid",
            "jobs_seen": 0,
            "jobs_saved": 0,
            "duplicates_skipped": 0,
            "contacts_started": 0,
            "greetings_sent": 0,
            "input_method_results": [],
            "errors": ["max_seconds_invalid"],
            "max_seconds": max_seconds,
            "remaining_seconds": max_seconds,
        }, 2)
    try:
        validate_llm_settings(settings)
    except LLMError as error:
        return _emit({
            "operation_id": operation_id,
            "workflow": "new_jobs",
            "status": "failed",
            "reason": error.reason,
            "jobs_seen": 0,
            "jobs_saved": 0,
            "duplicates_skipped": 0,
            "contacts_started": 0,
            "greetings_sent": 0,
            "errors": [error.reason],
            "input_method_results": [],
            "max_seconds": max_seconds,
            "remaining_seconds": max_seconds,
        }, 1)

    db_path = Path(settings.db_path)
    if str(db_path) != ":memory:":
        db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = None
    try:
        connection = open_db(db_path)
        trace = TraceContext.create(log_dir=settings.trace_log_dir)
        device = AndroidAdbDevice(
            getattr(args, "serial"), config=settings.to_adb_config(), trace=trace,
        )
        actions = BossActions(device, boss_package=settings.boss_package)
        ctx = RunContext(
            connection=connection,
            operation_id=operation_id,
            max_seconds=max_seconds,
            # One B2 action includes IME preparation, UI reads, send verification
            # and restoration; all share this action budget and the run deadline.
            timeout_s=max(60.0, settings.default_timeout_s),
        )
        result = run_new_job_batch(
            ctx,
            actions,
            compose_greeting=lambda job: compose_greeting(
                job, settings, timeout_s=ctx.remaining_seconds(),
            ),
            keyboard_package=settings.adb_keyboard_package,
            batch_size=settings.batch_size,
            daily_job_limit=settings.daily_job_limit,
            cooldown_minutes=settings.job_cooldown_minutes,
            manual_authorized=getattr(args, "manual", False),
            evidence_dir=getattr(args, "evidence_dir", None),
        )
        return _emit(result.as_dict(), 0 if result.status in {"completed", "skipped"} else 1)
    except Exception:
        return _emit({
            "operation_id": operation_id,
            "workflow": "new_jobs",
            "status": "failed",
            "reason": "workflow_setup_failed",
            "jobs_seen": 0,
            "jobs_saved": 0,
            "duplicates_skipped": 0,
            "contacts_started": 0,
            "greetings_sent": 0,
            "errors": ["workflow_setup_failed"],
            "input_method_results": [],
            "max_seconds": max_seconds,
            "remaining_seconds": max_seconds,
        }, 1)
    finally:
        if connection is not None:
            connection.close()


def _emit(payload: dict[str, object], exit_code: int) -> int:
    """把一份状态 JSON 以单行输出，不包含职位或消息正文。"""

    print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    return exit_code


__all__ = ["new_jobs_command"]
