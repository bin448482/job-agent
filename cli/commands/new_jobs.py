"""执行 BOSS 新职位批次 CLI，并只输出不含正文的单行 JSON。"""

from __future__ import annotations

from pathlib import Path

from actions.boss import BossActions
from config.settings import Settings
from database.queries import open_db
from actions.device import AndroidAdbDevice, TraceContext
from llm.preflight import load_profile
from llm.schemas import Profile
from workflows.boss.new_jobs import new_operation_id, run_new_job_batch
from workflows.context import RunContext
from workflows.llm import compose_greeting

from .._output import emit_json as _emit


def _load_profile(profile_argument: object = None) -> Profile | None:
    """读取指定本机画像用于招呼覆盖；文件缺失或非法时返回 None，不阻断批次。"""

    from ._profile_store import default_profile_path, resolve_path

    profile_path = resolve_path(
        profile_argument if isinstance(profile_argument, str) and profile_argument else None,
        default_profile_path(),
    )
    from llm.preferences import attach_preferences_for_profile

    profile = load_profile(profile_path).profile
    return attach_preferences_for_profile(profile, Path.cwd())


def new_jobs_command(args: object) -> int:
    """加载本机画像后创建设备 facade 并运行一次新职位批次。"""

    settings: Settings = getattr(args, "settings")
    operation_id = getattr(args, "operation_id", None) or new_operation_id()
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
        profile = _load_profile(getattr(args, "profile", None))
    except ValueError as error:
        reason = str(error) if str(error) else "preferences_invalid"
        return _emit({
            "operation_id": operation_id,
            "workflow": "new_jobs",
            "status": "failed",
            "reason": reason,
            "jobs_seen": 0,
            "jobs_saved": 0,
            "duplicates_skipped": 0,
            "contacts_started": 0,
            "greetings_sent": 0,
            "input_method_results": [],
            "errors": [reason],
            "max_seconds": max_seconds,
            "remaining_seconds": max_seconds,
        }, 2)
    greeting = compose_greeting(profile)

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
            authorization_sources=getattr(args, "authorization_sources", {}),
            # One B2 action includes IME preparation, UI reads, send verification
            # and restoration; all share this action budget and the run deadline.
            timeout_s=max(60.0, settings.default_timeout_s),
        )
        result = run_new_job_batch(
            ctx,
            actions,
            compose_greeting=lambda job: greeting,
            keyboard_package=settings.adb_keyboard_package,
            batch_size=settings.batch_size,
            daily_job_limit=settings.daily_job_limit,
            cooldown_minutes=settings.job_cooldown_minutes,
            manual_authorized=getattr(args, "manual", False),
            evidence_dir=getattr(args, "evidence_dir", None),
            # 提供 settings 才启用“沟通入口缺失”截图审核；未配置模型时审核失败即按原合同暂停。
            settings=settings,
            evidence_root=getattr(args, "evidence_dir", None),
            profile=profile,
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


__all__ = ["new_jobs_command"]
