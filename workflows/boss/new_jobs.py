"""运行 BOSS 新职位一次性批次并在不确定结果时保留现场。"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from actions.boss import BossActionError, BossActions, JobDetail, JobSummary, JobsSource, PageKind
from actions.device.interface import DeviceError, DeviceState
from actions.device.trace import trace_unavailable_marker
from config.settings import Settings
from typing import Any

from ..context import RunContext
from .. import monitor, records
from .unread_visual import VisualEvidenceStore, capture_frame, review_stage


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
    contacts_started: int
    greetings_sent: int
    input_method_results: tuple[dict[str, object], ...]
    errors: tuple[str, ...]
    max_seconds: int
    remaining_seconds: float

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
    contacts_started: int = 0
    greetings_sent: int = 0
    input_method_results: list[dict[str, object]] = field(default_factory=list)


def _phase(journal: monitor.Journal | None, phase: str, status: str = "ok", **fields: object) -> None:
    """在既有动作边界发一条脱敏 phase 事件；journal 缺失时为空操作。"""

    if journal is None:
        return
    journal.emit("phase.end", phase=phase, status=status, **fields)


def _phase_start(journal: monitor.Journal | None, phase: str, **fields: object) -> None:
    """在既有动作开始前发一条脱敏 phase 事件；journal 缺失时为空操作。"""

    if journal is None:
        return
    journal.emit("phase.start", phase=phase, status="running", **fields)


def _summary_key(summary: JobSummary) -> str:
    """为当前运行识别卡片，不把临时卡片坐标当作职位身份。"""

    ref = summary.ref
    if ref.stable_id:
        return f"id:{ref.stable_id}"
    fields = (
        ref.title, ref.company, ref.recruiter, summary.salary, summary.location,
    )
    encoded = json.dumps(
        [" ".join(value.casefold().split()) if value and value.strip() else None for value in fields],
        ensure_ascii=False,
    )
    return "identity:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _remaining_timeout(ctx: RunContext) -> float:
    """返回动作可用的单次超时，不超过批次剩余总预算。"""

    remaining = ctx.remaining_seconds()
    if remaining <= 0:
        raise TimeoutError("time_budget_reached")
    return min(ctx.timeout_s, remaining)


def _job_closed_by_vision(
    ctx: RunContext,
    actions: BossActions,
    *,
    settings: Settings | None,
    store: VisualEvidenceStore | None,
    transport: Any,
    prompt_dir: Any,
    journal: monitor.Journal | None,
) -> bool:
    """在详情页找不到沟通入口时，用当前截图判定该职位是否已关闭。

    只有视觉审核明确给出 ``job_closed``（页面已停止招聘/已关闭且无沟通入口）
    才返回 True；未配置模型、审核失败、页面不明或结论非匹配一律返回 False，
    由调用方按原合同暂停，不把无法判读当成已关闭。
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
            observer=journal,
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

    monitor.emit_summary(
        monitor.journal_for(ctx.operation_id),
        "new_jobs",
        status=status,
        reason=reason,
        counts={
            "jobs_seen": counts.jobs_seen,
            "jobs_saved": counts.jobs_saved,
            "duplicates_skipped": counts.duplicates_skipped,
            "skipped_completed": counts.skipped_completed,
            "skipped_reconciliation": counts.skipped_reconciliation,
            "skipped_closed": counts.skipped_closed,
            "contacts_started": counts.contacts_started,
            "greetings_sent": counts.greetings_sent,
        },
    )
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
        contacts_started=counts.contacts_started,
        greetings_sent=counts.greetings_sent,
        input_method_results=tuple(counts.input_method_results),
        errors=tuple(errors),
        max_seconds=ctx.max_seconds,
        remaining_seconds=round(ctx.remaining_seconds(), 3),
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
    journal = monitor.journal_for(ctx.operation_id)
    device_trace = getattr(getattr(actions, "device", None), "trace", None)
    visual_store = None
    if settings is not None:
        root = (
            Path(evidence_root) if evidence_root is not None
            else Path(settings.trace_log_dir).parent / "recovery"
        )
        visual_store = VisualEvidenceStore(root, ctx.operation_id)
    monitor.note_device_trace(journal, device_trace)
    if records.pending_operation_ids(ctx.connection):
        return _result(ctx, counts, status="paused", reason="pending_operation", errors=["pending_operation"])
    if any(row['decision_type'] not in {'conversation_start', 'send_text'}
           for row in records.unresolved_job_decisions(ctx.connection)):
        return _result(ctx, counts, status="paused", reason="needs_reconciliation", errors=["needs_reconciliation"])
    if records.completed_at_local_day(ctx.connection) >= daily_job_limit:
        return _result(ctx, counts, status="skipped", reason="daily_limit_reached", errors=errors)
    if not manual_authorized and records.cooldown_remaining_seconds(ctx.connection, cooldown_minutes):
        return _result(ctx, counts, status="skipped", reason="cooldown_active", errors=errors)

    try:
        device_state = actions.device.get_state(timeout_s=_remaining_timeout(ctx))
    except DeviceError as error:
        return _result(ctx, counts, status="skipped", reason=error.reason, errors=[error.reason])
    finally:
        monitor.note_device_trace(journal, device_trace)
    if device_state != DeviceState.READY:
        return _result(ctx, counts, status="skipped", reason=f"device_{device_state.value}", errors=[])

    try:
        records.create_operation(ctx)
    except Exception:
        return _result(ctx, counts, status="failed", reason="operation_create_failed", errors=["operation_create_failed"])

    try:
        _phase_start(journal, "open_jobs")
        page = actions.open_jobs(JobsSource.NEW_NOTICE, timeout_s=_remaining_timeout(ctx))
        _phase(journal, "open_jobs", status="ok")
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

            _phase_start(journal, "read_job_list")
            listing = actions.read_job_list(timeout_s=_remaining_timeout(ctx))
            _phase(journal, "read_job_list", status="ok", count=len(listing.items))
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
            _phase_start(journal, "select_candidate")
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
                if state == "needs_reconciliation":
                    if job_id not in skipped_ids:
                        skipped_ids.add(job_id)
                        counts.duplicates_skipped += 1
                        counts.skipped_reconciliation += 1
                    continue
                if job_id in vanished_ids:
                    continue
                candidate = summary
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
            _phase(journal, "select_candidate", status="ok")
            _phase_start(journal, "open_job")
            try:
                detail = actions.open_job(
                    candidate.ref, timeout_s=_remaining_timeout(ctx),
                    **({"evidence_dir": evidence_dir} if evidence_dir is not None else {}),
                )
                records.save_job_detail(ctx, job_id, detail)
                _phase(journal, "open_job", status="ok")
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

            try:
                _phase_start(journal, "compose_greeting")
                greeting = compose_greeting(detail)
                _phase(journal, "compose_greeting", status="ok")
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

            _phase_start(journal, "start_conversation")
            conversation_decision = records.create_decision(
                ctx, job_id, "conversation_start", "verified_job_detail",
            )
            try:
                started = actions.start_conversation(candidate.ref, timeout_s=_remaining_timeout(ctx))
                conversation_key = records.save_conversation_start(ctx, job_id, started)
                records.finish_decision(ctx, conversation_decision, "performed", action_taken=True)
                _phase(journal, "start_conversation", status="ok")
            except records.RecordError as error:
                records.finish_decision(ctx, conversation_decision, "unknown", action_taken=True)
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
                        prompt_dir=prompt_dir, journal=journal,
                    )
                ):
                    records.finish_decision(
                        ctx, conversation_decision, "not_performed", action_taken=False,
                    )
                    counts.skipped_closed += 1
                    _phase(journal, "start_conversation", status="skipped", reason="job_closed")
                    try:
                        _phase_start(journal, "return_to_jobs")
                        returned = actions.return_to("jobs", timeout_s=_remaining_timeout(ctx))
                        _phase(journal, "return_to_jobs", status="ok")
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
            _phase_start(journal, "send_text")
            send_decision = records.create_decision(
                ctx,
                job_id,
                "send_text",
                json.dumps({"sha256": greeting_hash, "characters": len(greeting)}, sort_keys=True),
            )
            try:
                # 不再按聊天展示字段核验身份：会话已由当前详情的沟通按钮打开，
                # 聊天头与详情的公司/联系人展示并不等价（verify_identity=False）。
                sent = actions.send_text(
                    started.ref,
                    greeting,
                    keyboard_package=keyboard_package,
                    timeout_s=_remaining_timeout(ctx),
                    verify_identity=False,
                )
                _phase(journal, "send_text", status=sent.status if sent.status else "ok")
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
                records.finish_decision(
                    ctx, send_decision, result,
                    action_taken=sent.status in {"unknown", "failed"},
                    device_trace=trace_unavailable_marker(device_trace),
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
                _phase_start(journal, "return_to_jobs")
                returned = actions.return_to("jobs", timeout_s=_remaining_timeout(ctx))
                _phase(journal, "return_to_jobs", status="ok")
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
    finally:
        monitor.note_device_trace(journal, device_trace)


def new_operation_id() -> str:
    """生成不复用的本批次 operation ID。"""

    return uuid.uuid4().hex


__all__ = ["NewJobBatchResult", "new_operation_id", "run_new_job_batch"]
