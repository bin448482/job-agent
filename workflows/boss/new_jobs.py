"""运行 BOSS 新职位一次性批次并在不确定结果时保留现场。"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from actions.boss import BossActionError, BossActions, JobDetail, JobRef, JobSummary, JobsSource, PageKind
from actions.device.interface import DeviceError, DeviceState
from actions.device.trace import trace_unavailable_marker
from config.settings import Settings
from llm.preflight import project_profile
from llm.schemas import Profile
from typing import Any

from ..context import RunContext
from .. import records
from .role_fit import GRADE_MISMATCH, GRADE_UNCERTAIN, RoleFitEvaluation, evaluate_role_fit
from .unread_visual import VisualEvidenceStore, capture_frame, review_stage


# 真机一个职位的完整链路（open_job ~12.5s + start_conversation ~12.5s + send_text
# 含输入/发送核验 + return_to）实测约 55–60s（2026-12-16 批次，见
# docs/BOSS直聘_新职位批次工作流_实施计划.md）。剩余预算低于该余量时不再开始下一个
# 职位的外部副作用，改用既有 time_budget_reached 干净收尾，避免输入后 dump_ui 超时
# 形成 send_text=unknown。阈值尚未实机校准，不新增配置项。
NEW_JOB_CHAIN_RESERVE_SECONDS = 60


@dataclass(frozen=True)
class NewJobBatchResult:
    """记录可供 CLI 输出的批次计数、状态与剩余总时间预算。"""

    operation_id: str
    workflow: str
    status: str
    reason: str | None
    jobs_seen: int
    jobs_saved: int
    duplicates_skipped: int
    skipped_completed: int
    skipped_reconciliation: int
    skipped_closed: int
    skipped_mismatch: int
    skipped_duplicate: int
    skipped_role_mismatch: int
    skipped_role_uncertain: int
    recovered_conversation_start: int
    contacts_started: int
    greetings_sent: int
    input_method_results: tuple[dict[str, object], ...]
    errors: tuple[str, ...]
    max_seconds: int
    remaining_seconds: float
    # True 表示存在可能已生效但未核实的副作用（如发送未知），供 auto 分类区分干净暂停。
    effect_may_have_occurred: bool = False

    def as_dict(self) -> dict[str, object]:
        """返回只含状态、计数和原因码的 JSON 安全结果。"""

        result = asdict(self)
        result["errors"] = list(self.errors)
        return result


@dataclass
class _Counts:
    """保存本次批次中已确认的职位和沟通数量。"""

    jobs_seen: int = 0
    jobs_saved: int = 0
    duplicates_skipped: int = 0
    skipped_completed: int = 0
    skipped_reconciliation: int = 0
    skipped_closed: int = 0
    skipped_mismatch: int = 0
    skipped_duplicate: int = 0
    skipped_role_mismatch: int = 0
    skipped_role_uncertain: int = 0
    recovered_conversation_start: int = 0
    contacts_started: int = 0
    greetings_sent: int = 0
    input_method_results: list[dict[str, object]] = field(default_factory=list)
    # 任一动作可能已生效但未核实时置真，最终写入结果供上层分类，不以 paused 一概而论。
    effect_may_have_occurred: bool = False


def _summary_key(summary: JobSummary) -> str:
    """为当前运行识别卡片，不把临时卡片坐标当作职位身份。"""

    if summary.ref.stable_id:
        return f"id:{summary.ref.stable_id}"
    return "identity:" + records._identity_key(records._identity_payload(summary))


def _remaining_timeout(ctx: RunContext) -> float:
    """返回动作可用的单次超时，不超过批次剩余总预算。"""

    remaining = ctx.remaining_seconds()
    if remaining <= 0:
        raise TimeoutError("time_budget_reached")
    return min(ctx.timeout_s, remaining)


_JOB_CLOSED_TEXT_MARKERS = ("该职位已关闭", "停止招聘")


def _job_closed_by_xml(ui_xml: str | None) -> bool:
    """在沟通入口缺失的详情页按明确关闭文案判定职位已关闭。"""

    if not isinstance(ui_xml, str) or not ui_xml:
        return False
    return any(marker in ui_xml for marker in _JOB_CLOSED_TEXT_MARKERS)


def _job_closed_by_vision(
    ctx: RunContext,
    actions: BossActions,
    *,
    settings: Settings | None,
    store: VisualEvidenceStore | None,
    transport: Any,
    prompt_dir: Any,
) -> bool:
    """在详情页找不到沟通入口时，用当前页面判定该职位是否已关闭。

    详情页 XML 同时具备明确关闭文案（``该职位已关闭``/``停止招聘``）时直接
    按结构证据返回 True，不再调用视觉模型；否则只有视觉审核明确给出
    ``job_closed`` 才返回 True。未配置模型、审核失败、页面不明或结论非匹配
    一律返回 False，由调用方按原合同暂停，不把无法判读当成已关闭。
    """

    if settings is None or store is None:
        return False
    try:
        frame = capture_frame(
            store=store,
            actions=actions,
            timeout_s=_remaining_timeout(ctx),
            role="current",
            caption="详情页沟通入口缺失",
            stage="action_missing_check",
            expected_package=settings.boss_package,
        )
        if _job_closed_by_xml(frame.ui_xml):
            return True
        result = review_stage(
            settings=settings,
            review_point="jobs_action_missing",
            stage="check",
            frames=[frame],
            expected_package=settings.boss_package,
            capture_ref=frame.reference,
            target=None,
            transport=transport,
            prompt_dir=prompt_dir,
        )
    except Exception:
        return False
    observation = result.observation
    return bool(
        result.status == "passed"
        and observation is not None
        and observation.decision == "matched"
        and observation.observed_page == "job_closed"
    )


def _result(
    ctx: RunContext,
    counts: _Counts,
    *,
    status: str,
    reason: str | None,
    errors: list[str],
) -> NewJobBatchResult:
    """组装不包含职位正文、聊天正文或凭据的批次报告。"""

    return NewJobBatchResult(
        operation_id=ctx.operation_id,
        workflow="new_jobs",
        status=status,
        reason=reason,
        jobs_seen=counts.jobs_seen,
        jobs_saved=counts.jobs_saved,
        duplicates_skipped=counts.duplicates_skipped,
        skipped_completed=counts.skipped_completed,
        skipped_reconciliation=counts.skipped_reconciliation,
        skipped_closed=counts.skipped_closed,
        skipped_mismatch=counts.skipped_mismatch,
        skipped_duplicate=counts.skipped_duplicate,
        skipped_role_mismatch=counts.skipped_role_mismatch,
        skipped_role_uncertain=counts.skipped_role_uncertain,
        recovered_conversation_start=counts.recovered_conversation_start,
        contacts_started=counts.contacts_started,
        greetings_sent=counts.greetings_sent,
        input_method_results=tuple(counts.input_method_results),
        errors=tuple(errors),
        max_seconds=ctx.max_seconds,
        remaining_seconds=round(ctx.remaining_seconds(), 3),
        effect_may_have_occurred=counts.effect_may_have_occurred,
    )


def _finish(
    ctx: RunContext,
    counts: _Counts,
    *,
    status: str,
    reason: str | None,
    errors: list[str],
    operation_status: str | None = None,
) -> NewJobBatchResult:
    """先持久化运行终态，再返回结构化结果。"""

    records.finalize_operation(
        ctx,
        status=operation_status or status,
        reason=reason,
        completed=counts.greetings_sent,
    )
    return _result(ctx, counts, status=status, reason=reason, errors=errors)


def _stop_for_action_error(
    ctx: RunContext,
    counts: _Counts,
    error: BossActionError | DeviceError,
    *,
    errors: list[str],
    decision_id: int | None = None,
) -> NewJobBatchResult:
    """记录已知或未知动作结果并暂停，避免自动重放不确定副作用。"""

    reason = error.reason
    errors.append(reason)
    if getattr(error, "effect_may_have_occurred", False):
        counts.effect_may_have_occurred = True
    if decision_id is not None:
        device_operation_id = getattr(error, "device_operation_id", None)
        records.finish_decision(
            ctx,
            decision_id,
            "unknown" if error.effect_may_have_occurred else "failed",
            action_taken=error.effect_may_have_occurred,
            device_operation_id=device_operation_id,
            device_trace=trace_unavailable_marker(error),
        )
    try:
        return _finish(
            ctx, counts, status="paused", reason=reason, errors=errors,
            operation_status="paused",
        )
    except Exception:
        # Keep the durable operation pending if finalization itself cannot commit.
        return _result(ctx, counts, status="paused", reason="operation_finalize_failed", errors=errors)


def _count_skipped_duplicate(
    counts: _Counts, job_id: int, skipped_ids: set[int],
) -> None:
    """按本轮唯一职位计入重复会话跳过，避免同一职位多次计数。"""

    if job_id in skipped_ids:
        return
    skipped_ids.add(job_id)
    counts.duplicates_skipped += 1
    counts.skipped_duplicate += 1


def _count_role_skip(
    counts: _Counts,
    job_id: int,
    skipped_ids: set[int],
    reason: str,
) -> None:
    """按本轮唯一职位计入岗位方向跳过计数（mismatch/uncertain 分开统计）。"""

    if job_id in skipped_ids:
        return
    skipped_ids.add(job_id)
    if reason == records.ROLE_MISMATCH_SKIP_REASON:
        counts.skipped_role_mismatch += 1
    else:
        counts.skipped_role_uncertain += 1


def _job_role_fit(
    profile: Profile | None,
    *,
    title: str | None,
    company: str | None,
    description: str | None = None,
    salary: str | None = None,
) -> RoleFitEvaluation | None:
    """按本机可选岗位偏好与职位字段计算岗位匹配分级；无画像时不启用过滤。"""

    if profile is None:
        return None
    try:
        facts = project_profile(profile).facts
    except Exception:
        return None
    return evaluate_role_fit(
        (f"{fact.topic}\n{fact.text}" for fact in facts),
        job_title=title or "",
        job_company=company or "",
        job_description=description or "",
        job_salary=salary or "",
        salary_floor_k=getattr(profile, "salary_floor_k", None),
        preferences=getattr(profile, "preferences", None),
    )


def _role_skip_decision(
    ctx: RunContext,
    job_id: int,
    evaluation: RoleFitEvaluation,
    *,
    stage: str,
) -> str | None:
    """写入岗位方向跳过审计并返回稳定原因；写入失败暂停且不继续外部动作。"""

    reason = (
        records.ROLE_MISMATCH_SKIP_REASON
        if evaluation.grade == GRADE_MISMATCH
        else records.ROLE_UNCERTAIN_SKIP_REASON
    )
    evidence = {
        "role_fit": evaluation.grade,
        "category": evaluation.category,
        "stage": stage,
    }
    try:
        records.record_role_fit_skip(ctx, job_id, reason=reason, evidence=evidence)
    except records.RecordError as error:
        raise _RoleSkipPause(error.reason) from error
    return reason


class _RoleSkipPause(Exception):
    """岗位方向跳过审计写入失败时用于中止批次并返回稳定暂停原因。"""

    def __init__(self, reason: str) -> None:
        """保存稳定失败原因码供批次暂停结果复用。"""

        super().__init__(reason)
        self.reason = reason


def _return_to_jobs_after_skip(
    ctx: RunContext,
    actions: BossActions,
    counts: _Counts,
    errors: list[str],
) -> NewJobBatchResult | None:
    """跳过当前职位后返回新职位列表；失败时返回对应终态结果。"""

    try:
        returned = actions.return_to("jobs", timeout_s=_remaining_timeout(ctx))
    except TimeoutError:
        status = "completed" if counts.greetings_sent else "skipped"
        return _finish(
            ctx, counts, status=status, reason="time_budget_reached", errors=errors,
            operation_status="closed",
        )
    except (BossActionError, DeviceError) as error:
        return _stop_for_action_error(ctx, counts, error, errors=errors)
    if returned.kind != PageKind.JOBS or returned.source != JobsSource.NEW_NOTICE:
        return _finish(
            ctx, counts, status="paused", reason="return_to_jobs_unverified",
            errors=["return_to_jobs_unverified"], operation_status="paused",
        )
    return None


# 动作层把设备级失败包装为 BossActionError；这些原因仍需停止批次，其余场景不符按恢复失败继续。
_RECOVERY_DEVICE_FAILURE_REASONS = frozenset({
    "adb_unavailable", "command_failed", "invalid_output", "timeout",
})


def _recover_unknown_conversation_starts(
    ctx: RunContext,
    actions: BossActions,
    rows: list[dict[str, Any]],
    counts: _Counts,
) -> str | None:
    """对遗留 unknown conversation_start 逐条尽力做只读现场核对并安全收敛。

    每条先校验决定/operation/job 身份且无已开聊或问候语冲突，再调用动作层
    核对当前职位详情身份与不匹配建议层、只点击唯一 ``iv_close``。现场不在
    目标详情、身份/证据不符、弹层缺失或歧义、关闭未证实或记录冲突均保持
    unknown 零写库、不重放并继续下一条，后续列表扫描按 needs_reconciliation
    跳过该职位。仅在时间预算耗尽或设备级失败时返回需要停止批次的原因。
    """

    for row in rows:
        decision_id = int(row["decision_id"])
        job_id = int(row["job_id"])
        operation_id = str(row["operation_id"])
        try:
            status = records.conversation_start_recovery_status(
                ctx.connection, decision_id=decision_id, job_id=job_id,
                operation_id=operation_id,
            )
        except records.RecordError:
            continue
        if status == "already_skipped":
            continue
        if status != "ready":
            continue
        ref = JobRef(
            title=row.get("title"), company=row.get("company"),
            recruiter=row.get("recruiter"),
        )
        try:
            result = actions.recover_job_match_suggestion(
                ref, timeout_s=_remaining_timeout(ctx),
            )
        except TimeoutError:
            return "time_budget_reached"
        except DeviceError as error:
            return error.reason
        except BossActionError as error:
            if error.reason in _RECOVERY_DEVICE_FAILURE_REASONS:
                return error.reason
            continue
        except Exception:
            return "conversation_start_recovery_failed"
        if (
            getattr(result, "status", None) != "dismissed"
            or getattr(result, "reason", None) != records.JOB_MATCH_SKIP_REASON
        ):
            continue
        if (
            getattr(result, "identity_matched", False) is not True
            or getattr(result, "dialog_present", False) is not True
            or getattr(result, "returned_to_detail", False) is not True
            or type(getattr(result, "close_clicks", None)) is not int
            or getattr(result, "close_clicks", None) != 1
        ):
            continue
        evidence = {
            "dialog": records.JOB_MATCH_SKIP_REASON,
            "identity_matched": True,
            "closed": True,
            "returned_to_detail": True,
            "close_clicks": 1,
        }
        try:
            outcome = records.converge_unknown_conversation_start(
                ctx, decision_id=decision_id, job_id=job_id,
                operation_id=operation_id,
                reason=records.JOB_MATCH_SKIP_REASON, evidence=evidence,
            )
        except records.RecordError:
            continue
        if outcome == "converged":
            counts.recovered_conversation_start += 1
    return None


def run_new_job_batch(
    ctx: RunContext,
    actions: BossActions,
    *,
    compose_greeting: Callable[[JobDetail], str],
    keyboard_package: str,
    batch_size: int,
    daily_job_limit: int,
    cooldown_minutes: int,
    manual_authorized: bool = False,
    evidence_dir: str | Path | None = None,
    settings: Settings | None = None,
    transport: Any = None,
    prompt_dir: Any = None,
    evidence_root: str | Path | None = None,
    profile: Profile | None = None,
) -> NewJobBatchResult:
    """逐个核实新职位并发送招呼；人工确认可跳过冷却，日限始终生效。

    evidence_dir 可选，仅用于把 open_job 同一次点击前后的本机取证写到指定目录。
    settings 提供时才启用“沟通入口缺失”截图审核：仅当视觉审核明确判定职位已关闭
    时跳过该职位并返回列表继续；未提供或审核不明确时按原合同暂停。
    """

    for name, value in (
        ("batch_size", batch_size),
        ("daily_job_limit", daily_job_limit),
        ("cooldown_minutes", cooldown_minutes),
        ("max_seconds", ctx.max_seconds),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{name} must be a positive integer")

    counts = _Counts()
    errors: list[str] = []
    visual_store = None
    if settings is not None:
        root = (
            Path(evidence_root) if evidence_root is not None
            else Path(settings.trace_log_dir).parent / "recovery"
        )
        visual_store = VisualEvidenceStore(root, ctx.operation_id)
    if records.pending_operation_ids(ctx.connection):
        return _result(ctx, counts, status="paused", reason="pending_operation", errors=["pending_operation"])
    if any(row['decision_type'] not in {'conversation_start', 'send_text'}
           for row in records.unresolved_job_decisions(ctx.connection)):
        return _result(ctx, counts, status="paused", reason="needs_reconciliation", errors=["needs_reconciliation"])
    unknown_conversation_starts = records.unknown_conversation_start_decisions(ctx.connection)
    recovery_candidates: list[dict[str, Any]] = []
    for row in unknown_conversation_starts:
        try:
            recovery_status = records.conversation_start_recovery_status(
                ctx.connection, decision_id=int(row["decision_id"]),
                job_id=int(row["job_id"]), operation_id=str(row["operation_id"]),
            )
        except records.RecordError:
            # 身份/冲突未通过只保留原 unknown，不调用设备；列表扫描会按
            # needs_reconciliation 跳过该职位并继续其它职位。
            continue
        if recovery_status == "already_skipped":
            continue
        recovery_candidates.append(row)
    device_checked = False
    if recovery_candidates:
        try:
            device_state = actions.device.get_state(timeout_s=_remaining_timeout(ctx))
        except DeviceError as error:
            return _result(ctx, counts, status="skipped", reason=error.reason, errors=[error.reason])
        device_checked = True
        if device_state != DeviceState.READY:
            return _result(ctx, counts, status="skipped", reason=f"device_{device_state.value}", errors=[])
        recovery_failure = _recover_unknown_conversation_starts(
            ctx, actions, recovery_candidates, counts,
        )
        if recovery_failure is not None:
            status = "skipped" if recovery_failure == "time_budget_reached" else "paused"
            return _result(
                ctx, counts, status=status, reason=recovery_failure,
                errors=[recovery_failure],
            )
    if records.completed_at_local_day(ctx.connection) >= daily_job_limit:
        return _result(ctx, counts, status="skipped", reason="daily_limit_reached", errors=errors)
    if not manual_authorized and records.cooldown_remaining_seconds(ctx.connection, cooldown_minutes):
        return _result(ctx, counts, status="skipped", reason="cooldown_active", errors=errors)

    if not device_checked:
        try:
            device_state = actions.device.get_state(timeout_s=_remaining_timeout(ctx))
        except DeviceError as error:
            return _result(ctx, counts, status="skipped", reason=error.reason, errors=[error.reason])
        if device_state != DeviceState.READY:
            return _result(ctx, counts, status="skipped", reason=f"device_{device_state.value}", errors=[])

    try:
        records.create_operation(ctx)
    except Exception:
        return _result(ctx, counts, status="failed", reason="operation_create_failed", errors=["operation_create_failed"])

    try:
        page = actions.open_jobs(JobsSource.NEW_NOTICE, timeout_s=_remaining_timeout(ctx))
        if "no_notification" in page.markers:
            return _finish(ctx, counts, status="skipped", reason="no_notification", errors=errors)
        if page.kind != PageKind.JOBS or page.source != JobsSource.NEW_NOTICE:
            return _finish(
                ctx, counts, status="paused", reason="new_job_list_unverified",
                errors=["new_job_list_unverified"], operation_status="paused",
            )

        discovered_jobs: dict[str, int] = {}
        seen_keys: set[str] = set()
        skipped_ids: set[int] = set()
        vanished_ids: set[int] = set()
        while True:
            if ctx.remaining_seconds() <= 0:
                status = "completed" if counts.greetings_sent else "paused"
                return _finish(
                    ctx, counts, status=status, reason="time_budget_reached", errors=errors,
                    operation_status="closed",
                )
            if counts.greetings_sent >= batch_size:
                return _finish(ctx, counts, status="completed", reason="batch_size_reached", errors=errors,
                               operation_status="completed")
            if records.completed_at_local_day(ctx.connection) >= daily_job_limit:
                status = "completed" if counts.greetings_sent else "skipped"
                return _finish(ctx, counts, status=status, reason="daily_limit_reached", errors=errors,
                               operation_status="closed")

            listing = actions.read_job_list(timeout_s=_remaining_timeout(ctx))
            if listing.source != JobsSource.NEW_NOTICE:
                return _finish(
                    ctx, counts, status="paused", reason="new_job_list_source_lost",
                    errors=["new_job_list_source_lost"], operation_status="paused",
                )
            if listing.status == "empty" and not listing.items:
                return _finish(ctx, counts, status="completed" if counts.greetings_sent else "skipped",
                               reason="no_more_jobs", errors=errors,
                               operation_status="closed")
            if listing.status != "ready":
                return _finish(
                    ctx, counts, status="paused", reason="job_list_unclassified",
                    errors=["job_list_unclassified"], operation_status="paused",
                )

            candidate: JobSummary | None = None
            for summary in listing.items:
                key = _summary_key(summary)
                if key not in seen_keys:
                    seen_keys.add(key)
                    counts.jobs_seen += 1
                try:
                    job_id, inserted = records.save_job_discovery(ctx, summary, discovered_jobs)
                except records.RecordError as error:
                    return _finish(
                        ctx, counts, status="paused", reason=error.reason,
                        errors=[error.reason], operation_status="paused",
                    )
                except Exception:
                    return _finish(
                        ctx, counts, status="paused", reason="job_save_failed",
                        errors=["job_save_failed"], operation_status="paused",
                    )
                if inserted:
                    counts.jobs_saved += 1
                state = records.job_decision_state(ctx.connection, job_id)
                if state == "completed":
                    if job_id not in skipped_ids:
                        skipped_ids.add(job_id)
                        counts.duplicates_skipped += 1
                        counts.skipped_completed += 1
                    continue
                if state == "skipped_duplicate":
                    # 已由其它职位核验/正在处理同一会话：补记重复审计并跳过，
                    # 不打开职位、不开聊、不发送，也不改写既有 unknown 记录。
                    duplicate_info = records.duplicate_job_skip_reason(
                        ctx.connection, job_id=job_id,
                    )
                    if duplicate_info is not None:
                        try:
                            records.record_duplicate_job_skip(
                                ctx, job_id, reason=duplicate_info["reason"],
                                evidence=duplicate_info.get("evidence"),
                            )
                        except records.RecordError as error:
                            return _finish(
                                ctx, counts, status="paused", reason=error.reason,
                                errors=[error.reason], operation_status="paused",
                            )
                    _count_skipped_duplicate(counts, job_id, skipped_ids)
                    continue
                if state == "skipped_mismatch":
                    if job_id not in skipped_ids:
                        skipped_ids.add(job_id)
                        counts.duplicates_skipped += 1
                        counts.skipped_mismatch += 1
                    continue
                if state in {"skipped_role_mismatch", "skipped_role_uncertain"}:
                    _count_role_skip(
                        counts, job_id, skipped_ids,
                        records.ROLE_MISMATCH_SKIP_REASON
                        if state == "skipped_role_mismatch"
                        else records.ROLE_UNCERTAIN_SKIP_REASON,
                    )
                    continue
                if state == "needs_reconciliation":
                    if job_id not in skipped_ids:
                        skipped_ids.add(job_id)
                        counts.duplicates_skipped += 1
                        counts.skipped_reconciliation += 1
                    continue
                if job_id in vanished_ids:
                    continue
                list_role_fit = _job_role_fit(
                    profile,
                    title=summary.ref.title,
                    company=summary.ref.company,
                    salary=summary.salary,
                )
                if list_role_fit is not None and list_role_fit.grade in {
                    GRADE_MISMATCH, GRADE_UNCERTAIN,
                }:
                    try:
                        reason = _role_skip_decision(
                            ctx, job_id, list_role_fit, stage="list_card",
                        )
                    except _RoleSkipPause as error:
                        return _finish(
                            ctx, counts, status="paused", reason=error.reason,
                            errors=[error.reason], operation_status="paused",
                        )
                    _count_role_skip(counts, job_id, skipped_ids, reason or "")
                    continue
                if candidate is None:
                    candidate = summary
                if profile is None:
                    break

            if candidate is None:
                try:
                    next_page = actions.scroll_jobs("down", timeout_s=_remaining_timeout(ctx))
                except (BossActionError, DeviceError) as error:
                    return _stop_for_action_error(ctx, counts, error, errors=errors)
                if next_page.source != JobsSource.NEW_NOTICE:
                    return _finish(
                        ctx, counts, status="paused", reason="new_job_list_source_lost",
                        errors=["new_job_list_source_lost"], operation_status="paused",
                    )
                if next_page.status == "empty" and not next_page.items:
                    return _finish(ctx, counts, status="completed" if counts.greetings_sent else "skipped",
                                   reason="no_more_jobs", errors=errors,
                                   operation_status="closed")
                if next_page.status != "ready":
                    return _finish(
                        ctx, counts, status="paused", reason="job_list_unclassified",
                        errors=["job_list_unclassified"], operation_status="paused",
                    )
                if next_page.changed is False:
                    return _finish(ctx, counts, status="completed" if counts.greetings_sent else "skipped",
                                   reason="no_more_jobs", errors=errors,
                                   operation_status="closed")
                if next_page.changed is not True:
                    return _finish(
                        ctx, counts, status="paused", reason="list_end_unconfirmed",
                        errors=["list_end_unconfirmed"], operation_status="paused",
                    )
                continue

            job_id = discovered_jobs[_summary_key(candidate)]
            if ctx.remaining_seconds() <= NEW_JOB_CHAIN_RESERVE_SECONDS:
                # 剩余预算不足以完成一次完整链路：在点击 open_job 前干净收尾，保留已保存的
                # discovery 只读事实和已完成职位计数，不派发 open_job/沟通/输入/发送副作用。
                status = "completed" if counts.greetings_sent else "paused"
                return _finish(
                    ctx, counts, status=status, reason="time_budget_reached", errors=errors,
                    operation_status="closed",
                )
            duplicate_info = records.duplicate_job_skip_reason(
                ctx.connection, job_id=job_id,
                company=candidate.ref.company, contact=candidate.ref.recruiter,
                job_title=candidate.ref.title,
            )
            if duplicate_info is not None:
                try:
                    records.record_duplicate_job_skip(
                        ctx, job_id, reason=duplicate_info["reason"],
                        evidence=duplicate_info.get("evidence"),
                    )
                except records.RecordError as error:
                    return _finish(
                        ctx, counts, status="paused", reason=error.reason,
                        errors=[error.reason], operation_status="paused",
                    )
                _count_skipped_duplicate(counts, job_id, skipped_ids)
                continue
            try:
                detail = actions.open_job(
                    candidate.ref, timeout_s=_remaining_timeout(ctx),
                    **({"evidence_dir": evidence_dir} if evidence_dir is not None else {}),
                )
                records.save_job_detail(ctx, job_id, detail)
            except (BossActionError, DeviceError) as error:
                # 刷新后卡片在点击前消失：本批次跳过该职位 ID 并重新读取列表，
                # 只处理没有发生点击副作用的 job_not_visible。
                if (isinstance(error, BossActionError) and error.reason == "job_not_visible"
                        and not error.effect_may_have_occurred):
                    vanished_ids.add(job_id)
                    continue
                return _stop_for_action_error(ctx, counts, error, errors=errors)
            except records.RecordError as error:
                return _finish(ctx, counts, status="paused", reason=error.reason, errors=[error.reason],
                               operation_status="paused")
            except Exception:
                return _finish(ctx, counts, status="paused", reason="job_detail_save_failed",
                               errors=["job_detail_save_failed"], operation_status="paused")

            detail_role_fit = _job_role_fit(
                profile,
                title=detail.ref.title,
                company=detail.ref.company,
                description=detail.description,
                salary=detail.salary,
            )
            if detail_role_fit is not None and detail_role_fit.grade in {
                GRADE_MISMATCH, GRADE_UNCERTAIN,
            }:
                try:
                    reason = _role_skip_decision(
                        ctx, job_id, detail_role_fit, stage="job_detail",
                    )
                except _RoleSkipPause as error:
                    return _finish(
                        ctx, counts, status="paused", reason=error.reason,
                        errors=[error.reason], operation_status="paused",
                    )
                _count_role_skip(counts, job_id, skipped_ids, reason or "")
                stopped = _return_to_jobs_after_skip(ctx, actions, counts, errors)
                if stopped is not None:
                    return stopped
                continue

            duplicate_info = records.duplicate_job_skip_reason(
                ctx.connection, job_id=job_id,
                company=detail.ref.company, contact=detail.ref.recruiter,
                job_title=detail.ref.title,
            )
            if duplicate_info is not None:
                try:
                    records.record_duplicate_job_skip(
                        ctx, job_id, reason=duplicate_info["reason"],
                        evidence=duplicate_info.get("evidence"),
                    )
                except records.RecordError as error:
                    return _finish(
                        ctx, counts, status="paused", reason=error.reason,
                        errors=[error.reason], operation_status="paused",
                    )
                _count_skipped_duplicate(counts, job_id, skipped_ids)
                stopped = _return_to_jobs_after_skip(ctx, actions, counts, errors)
                if stopped is not None:
                    return stopped
                continue

            try:
                greeting = compose_greeting(detail)
            except Exception as error:
                reason = getattr(error, "reason", "greeting_generation_failed")
                if reason == "time_budget_reached":
                    status = "completed" if counts.greetings_sent else "skipped"
                    return _finish(ctx, counts, status=status, reason=reason, errors=[reason],
                                   operation_status="closed")
                return _finish(ctx, counts, status="paused", reason=reason, errors=[reason],
                               operation_status="paused")
            if not isinstance(greeting, str) or not greeting.strip():
                return _finish(ctx, counts, status="paused", reason="greeting_generation_empty",
                               errors=["greeting_generation_empty"], operation_status="paused")
            greeting = greeting.strip()
            if "\n" in greeting or "\r" in greeting or len(greeting) > 500:
                return _finish(ctx, counts, status="paused", reason="greeting_generation_invalid",
                               errors=["greeting_generation_invalid"], operation_status="paused")
            if ctx.remaining_seconds() <= 0:
                status = "completed" if counts.greetings_sent else "skipped"
                return _finish(ctx, counts, status=status, reason="time_budget_reached", errors=errors,
                               operation_status="closed")

            conversation_decision = records.create_decision(
                ctx, job_id, "conversation_start", "verified_job_detail",
            )
            try:
                started = actions.start_conversation(candidate.ref, timeout_s=_remaining_timeout(ctx))
                if getattr(started, "status", "started") != "started":
                    if (
                        getattr(started, "status", None) == "skipped"
                        and getattr(started, "reason", None) == "job_match_suggestion"
                    ):
                        records.finish_decision(
                            ctx, conversation_decision, "not_performed", action_taken=False,
                            reason="job_match_suggestion",
                            evidence={
                                "dialog": "job_match_suggestion",
                                "closed": True,
                                "returned_to_detail": True,
                                "close_clicks": 1,
                            },
                        )
                        counts.skipped_mismatch += 1
                        skipped_ids.add(job_id)
                        try:
                            returned = actions.return_to(
                                "jobs", timeout_s=_remaining_timeout(ctx),
                            )
                        except TimeoutError:
                            status = "completed" if counts.greetings_sent else "skipped"
                            return _finish(
                                ctx, counts, status=status, reason="time_budget_reached",
                                errors=errors, operation_status="closed",
                            )
                        except (BossActionError, DeviceError) as nav_error:
                            return _stop_for_action_error(ctx, counts, nav_error, errors=errors)
                        if (
                            returned.kind != PageKind.JOBS
                            or returned.source != JobsSource.NEW_NOTICE
                        ):
                            return _finish(
                                ctx, counts, status="paused", reason="return_to_jobs_unverified",
                                errors=["return_to_jobs_unverified"], operation_status="paused",
                            )
                        continue
                    records.finish_decision(ctx, conversation_decision, "unknown", action_taken=True)
                    counts.effect_may_have_occurred = True
                    reason = getattr(started, "reason", None) or "conversation_start_unverified"
                    return _finish(
                        ctx, counts, status="paused", reason=reason, errors=[reason],
                        operation_status="paused",
                    )
                started_key = records.conversation_key_for_ref(started.ref)
                duplicate_info = records.duplicate_job_skip_reason(
                    ctx.connection, job_id=job_id, conversation_key=started_key,
                )
                if duplicate_info is not None:
                    # 已打开同一会话但该会话已有其它职位核验的招呼：不创建/进入
                    # send_text，记下会话已打开事实与重复跳过审计后返回列表继续。
                    records.finish_decision(
                        ctx, conversation_decision, "performed", action_taken=True,
                    )
                    try:
                        records.record_duplicate_job_skip(
                            ctx, job_id, reason=duplicate_info["reason"],
                            evidence=duplicate_info.get("evidence"),
                        )
                    except records.RecordError as error:
                        return _finish(
                            ctx, counts, status="paused", reason=error.reason,
                            errors=[error.reason], operation_status="paused",
                        )
                    _count_skipped_duplicate(counts, job_id, skipped_ids)
                    stopped = _return_to_jobs_after_skip(ctx, actions, counts, errors)
                    if stopped is not None:
                        return stopped
                    continue
                conversation_key = records.save_conversation_start(ctx, job_id, started)
                records.finish_decision(ctx, conversation_decision, "performed", action_taken=True)
            except records.RecordError as error:
                records.finish_decision(ctx, conversation_decision, "unknown", action_taken=True)
                counts.effect_may_have_occurred = True
                return _finish(ctx, counts, status="paused", reason=error.reason,
                               errors=[error.reason], operation_status="paused")
            except TimeoutError:
                records.finish_decision(ctx, conversation_decision, "failed", action_taken=False)
                status = "completed" if counts.greetings_sent else "skipped"
                return _finish(ctx, counts, status=status, reason="time_budget_reached", errors=errors,
                               operation_status="closed")
            except (BossActionError, DeviceError) as error:
                # 详情页没有可用的沟通入口且零点击副作用时，先看截图确认职位是否已关闭；
                # 只有明确关闭才跳过该职位并返回列表继续，其余情况保持原暂停合同。
                if (
                    isinstance(error, BossActionError)
                    and error.reason == "communication_action_unavailable"
                    and not error.effect_may_have_occurred
                    and _job_closed_by_vision(
                        ctx, actions,
                        settings=settings, store=visual_store, transport=transport,
                        prompt_dir=prompt_dir,
                    )
                ):
                    records.finish_decision(
                        ctx, conversation_decision, "not_performed", action_taken=False,
                    )
                    counts.skipped_closed += 1
                    try:
                        returned = actions.return_to("jobs", timeout_s=_remaining_timeout(ctx))
                    except (BossActionError, DeviceError) as nav_error:
                        return _stop_for_action_error(ctx, counts, nav_error, errors=errors)
                    if (
                        returned.kind != PageKind.JOBS
                        or returned.source != JobsSource.NEW_NOTICE
                    ):
                        return _finish(
                            ctx, counts, status="paused", reason="return_to_jobs_unverified",
                            errors=["return_to_jobs_unverified"], operation_status="paused",
                        )
                    continue
                return _stop_for_action_error(
                    ctx, counts, error, errors=errors, decision_id=conversation_decision,
                )
            except Exception:
                return _finish(ctx, counts, status="paused", reason="conversation_save_failed",
                               errors=["conversation_save_failed"], operation_status="paused")
            if started.mode in {"new_contact", "new_job_contact"}:
                counts.contacts_started += 1

            greeting_hash = hashlib.sha256(greeting.encode("utf-8")).hexdigest()
            send_decision = records.create_decision(
                ctx,
                job_id,
                "send_text",
                json.dumps({
                    "sha256": greeting_hash,
                    "characters": len(greeting),
                    "conversation_key": conversation_key,
                }, sort_keys=True),
            )
            try:
                try:
                    replace_draft_sha256 = records.known_auto_draft_hashes(
                        ctx.connection, conversation_key,
                    )
                except records.RecordError:
                    replace_draft_sha256 = ()
                # 不再按聊天展示字段核验身份：会话已由当前详情的沟通按钮打开，
                # 聊天头与详情的公司/联系人展示并不等价（verify_identity=False）。
                sent = actions.send_text(
                    started.ref,
                    greeting,
                    keyboard_package=keyboard_package,
                    timeout_s=_remaining_timeout(ctx),
                    verify_identity=False,
                    replace_verified_draft_sha256=replace_draft_sha256,
                )
            except TimeoutError:
                records.finish_decision(ctx, send_decision, "failed", action_taken=False)
                status = "completed" if counts.greetings_sent else "paused"
                return _finish(ctx, counts, status=status, reason="time_budget_reached", errors=errors,
                               operation_status="closed")
            except (BossActionError, DeviceError) as error:
                counts.input_method_results.append({
                    "job_id": job_id,
                    "send": "unknown" if error.effect_may_have_occurred else "not_performed",
                    "prepare": "not_returned",
                    "restore": "not_returned",
                })
                return _stop_for_action_error(ctx, counts, error, errors=errors, decision_id=send_decision)
            counts.input_method_results.append({
                "job_id": job_id,
                "send": sent.status,
                "prepare": sent.input_method_prepare,
                "restore": sent.input_method_restore,
            })
            if sent.status != "performed" or sent.new_outbound_messages != 1:
                result = "unknown" if sent.status == "unknown" else "failed"
                if result == "unknown":
                    counts.effect_may_have_occurred = True
                records.finish_decision(
                    ctx, send_decision, result,
                    action_taken=sent.status in {"unknown", "failed"},
                    device_trace=trace_unavailable_marker(actions.device.trace),
                )
                reason = sent.reason or "send_not_verified"
                return _finish(ctx, counts, status="paused", reason=reason, errors=[reason],
                               operation_status="paused")
            try:
                records.save_sent_greeting(ctx, job_id, conversation_key, greeting, send_decision)
            except Exception:
                return _result(ctx, counts, status="paused", reason="sent_message_save_failed",
                               errors=["sent_message_save_failed"])
            counts.greetings_sent += 1
            if sent.input_method_restore not in {"restored", "not_needed"}:
                restore_decision = records.create_decision(
                    ctx, job_id, "input_method_restore", sent.input_method_restore,
                )
                records.finish_decision(
                    ctx, restore_decision, "unknown", action_taken=False,
                )
                return _finish(
                    ctx, counts, status="paused", reason="input_method_restore_failed",
                    errors=["input_method_restore_failed"], operation_status="paused",
                )

            try:
                returned = actions.return_to("jobs", timeout_s=_remaining_timeout(ctx))
            except (BossActionError, DeviceError) as error:
                return _stop_for_action_error(ctx, counts, error, errors=errors)
            if returned.kind != PageKind.JOBS or returned.source != JobsSource.NEW_NOTICE:
                return _finish(
                    ctx, counts, status="paused", reason="return_to_jobs_unverified",
                    errors=["return_to_jobs_unverified"], operation_status="paused",
                )
    except (BossActionError, DeviceError) as error:
        return _stop_for_action_error(ctx, counts, error, errors=errors)
    except TimeoutError:
        status = "completed" if counts.greetings_sent else "paused"
        return _finish(ctx, counts, status=status, reason="time_budget_reached", errors=errors,
                       operation_status="closed")
    except Exception:
        return _finish(ctx, counts, status="paused", reason="workflow_failed", errors=["workflow_failed"],
                       operation_status="paused")


def new_operation_id() -> str:
    """生成不复用的本批次 operation ID。"""

    return uuid.uuid4().hex


__all__ = ["NewJobBatchResult", "new_operation_id", "run_new_job_batch"]
