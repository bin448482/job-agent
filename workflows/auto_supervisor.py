"""自动工作 supervisor 的离线循环骨架。

只定义状态、执行请求/结果和循环；真正的设备执行由注入的 executor 完成。
unknown 或可能副作用会隔离该动作并切换到只读模式，不自动重试。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Protocol

from .auto_scheduler import (
    SchedulerState,
    halt_reason_for,
    plan_next,
)
from .unread_classification import (
    CATEGORY_REVIEW,
    CATEGORY_RETRYABLE,
    CATEGORY_UNKNOWN,
    CATEGORY_USER_CONFIRM,
    classify_unread_reason,
)

READ_ONLY_ACTIONS = frozenset({"cleanup"})
DEFAULT_UNREAD_REFRESH_SECONDS = 15 * 60
DEFAULT_MAX_UNREAD_RETRIES = 2


@dataclass(frozen=True)
class ExecutionRequest:
    """交给执行器的一次动作；只读模式只允许 cleanup dry-run。"""

    action: str
    dry_run: bool = False

    def __post_init__(self) -> None:
        if self.action not in {"unread_messages", "new_jobs", "cleanup"}:
            raise ValueError("unsupported action")
        if self.dry_run and self.action != "cleanup":
            raise ValueError("dry_run only supports cleanup")


@dataclass(frozen=True)
class ExecutionResult:
    """执行器返回的脱敏结果；不含正文或设备证据。"""

    action: str
    status: str
    reason: str | None = None
    effect_may_have_occurred: bool = False
    counts: dict = field(default_factory=dict)
    # 未读结果的 A/B/C/unknown/device 分类；为空时由 supervisor 按状态/原因推导。
    category: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.action, str) or not self.action:
            raise ValueError("action must be a non-empty string")
        if not isinstance(self.status, str) or not self.status:
            raise ValueError("status must be a non-empty string")
        if not isinstance(self.counts, dict):
            raise ValueError("counts must be a dict")


@dataclass
class SupervisorMemory:
    """跨步骤的少量内存状态；不保存正文、证据或设备对象。"""

    unread_pending: int = 1
    unread_refresh_s: int = DEFAULT_UNREAD_REFRESH_SECONDS
    next_unread_check_at: float = 0.0
    unread_retries: int = 0
    unread_incomplete: bool = False
    quarantined: set[str] = field(default_factory=set)
    done_actions: set[str] = field(default_factory=set)
    read_only: bool = False
    # 非静默停机时向用户/agent/bot 展示的脱敏交互请求；不含正文或证据路径。
    needs_user: dict | None = None
    review_required: bool = False


@dataclass(frozen=True)
class StepRecord:
    """一次决策与执行结果的脱敏记录。"""

    action: str
    reason: str
    status: str
    dry_run: bool
    halted_reason: str | None
    # 执行器返回的子工作流原因码（如 paused 的具体 reason），与调度决策原因分开记录。
    result_reason: str | None = None


@dataclass(frozen=True)
class SupervisorSummary:
    """循环结束摘要；steps 只含动作名、原因、状态与停机标记。"""

    steps: tuple[StepRecord, ...]
    stopped_reason: str
    quarantined: frozenset[str]
    done_actions: frozenset[str]
    read_only: bool
    unread_incomplete: bool = False
    unread_retries: int = 0
    needs_user: dict | None = None
    review_required: bool = False


class Executor(Protocol):
    """把一次动作请求交给真实或假执行器。"""

    def run(self, request: ExecutionRequest) -> ExecutionResult:
        """执行一个动作并返回脱敏结果。"""


StateProvider = Callable[[SupervisorMemory], SchedulerState]
Clock = Callable[[], float]
Sleep = Callable[[float], None]


def _idle_stop(reason: str) -> str | None:
    """把不可继续的 idle 原因映射为停机原因；可等待的返回 None。"""

    if reason in {"halted", "device_unavailable"}:
        return reason
    return None


def run_supervisor(
    *,
    state_provider: StateProvider,
    executor: Executor,
    memory: SupervisorMemory | None = None,
    max_actions: int = 20,
    max_idle_waits: int = 4,
    max_unread_retries: int = DEFAULT_MAX_UNREAD_RETRIES,
    clock: Clock = time.monotonic,
    sleep: Sleep = time.sleep,
) -> SupervisorSummary:
    """按优先级循环执行动作，直到上限、掉线或只读空闲。

    unknown/可能副作用：把该动作加入 quarantine，切换到只读模式，只继续
    cleanup dry-run；失败动作不再被选择。设备不可用或 halted 状态直接停机。
    未读只有明确 completed 才释放最高优先级；其余结果保持 unread_pending 并
    有界重试，重试耗尽后以 unread_incomplete 停机，绝不清零让低优先级越过。
    """

    if max_actions <= 0:
        raise ValueError("max_actions must be positive")
    if max_idle_waits < 0:
        raise ValueError("max_idle_waits must be non-negative")
    if max_unread_retries < 0:
        raise ValueError("max_unread_retries must be non-negative")
    memory = memory or SupervisorMemory()
    steps: list[StepRecord] = []
    executed = 0
    idle_waits = 0

    def summary(reason: str) -> SupervisorSummary:
        """按当前内存状态构造脱敏摘要，保留未读未完成与重试审计。"""

        return SupervisorSummary(
            tuple(steps), reason, frozenset(memory.quarantined),
            frozenset(memory.done_actions), memory.read_only,
            unread_incomplete=memory.unread_incomplete,
            unread_retries=memory.unread_retries,
            needs_user=memory.needs_user,
            review_required=memory.review_required,
        )

    def _ensure_needs_user(category: str, kind: str, reason: str | None, **extra: object) -> None:
        """首次需要用户交互时登记脱敏需求；不覆盖已有更具体的分类。"""

        if memory.needs_user is None:
            payload: dict[str, object] = {
                "category": category,
                "kind": kind,
                "reason": reason or "unknown",
            }
            payload.update(extra)
            memory.needs_user = payload

    while executed < max_actions:
        now = clock()
        if (
            not memory.read_only
            and memory.unread_pending == 0
            and now >= memory.next_unread_check_at
        ):
            # 空闲刷新：只触发一次未读扫描，扫描结果由执行器/调用方更新。
            memory.unread_pending = 1

        state = state_provider(memory)
        decision = plan_next(
            state,
            skip=frozenset(memory.quarantined | memory.done_actions),
            read_only=memory.read_only,
        )
        if decision.action == "idle":
            if decision.reason == "review_pending":
                # 存在待人工审核项：非静默停在批次边界，等待用户处理后重跑。
                memory.review_required = True
                _ensure_needs_user(CATEGORY_REVIEW, "review_pending", "review_pending")
                return summary("review_required")
            stop = _idle_stop(decision.reason)
            if stop is not None:
                return summary(stop)
            if decision.next_wait_s > 0:
                sleep(decision.next_wait_s)
            idle_waits += 1
            if idle_waits >= max_idle_waits:
                return summary("idle_limit")
            continue

        dry_run = memory.read_only and decision.action in READ_ONLY_ACTIONS
        result = executor.run(ExecutionRequest(decision.action, dry_run=dry_run))
        executed += 1
        halt = halt_reason_for(
            decision.action,
            result.status,
            effect_may_have_occurred=result.effect_may_have_occurred,
        )
        if halt:
            memory.quarantined.add(decision.action)
            memory.read_only = True
            if decision.action == "unread_messages":
                _ensure_needs_user(
                    CATEGORY_UNKNOWN, "unknown_quarantine",
                    result.reason or result.status,
                )
            steps.append(
                StepRecord(decision.action, decision.reason, result.status, dry_run, halt,
                           result_reason=result.reason)
            )
            # 用户选择“隔离该任务继续只读”：不重试失败动作，继续 cleanup dry-run。
            continue
        if result.status == "device_disconnected":
            _ensure_needs_user(
                "device", "device_disconnected", result.reason or "device_disconnected",
            )
            steps.append(
                StepRecord(decision.action, decision.reason, result.status, dry_run, "device_disconnected",
                           result_reason=result.reason)
            )
            return summary("device_disconnected")

        if decision.action == "unread_messages":
            category = result.category or classify_unread_reason(
                result.reason, status=result.status,
            )
            if result.status == "completed" or category == "completed":
                memory.unread_pending = 0
                memory.unread_incomplete = False
                memory.unread_retries = 0
                memory.next_unread_check_at = clock() + memory.unread_refresh_s
                steps.append(StepRecord(
                    decision.action, decision.reason, result.status, dry_run, None,
                    result_reason=result.reason,
                ))
                idle_waits = 0
                continue
            if category == CATEGORY_UNKNOWN:
                # 未捕获异常/未知副作用：保守隔离不重放，同时非静默告知用户核对。
                memory.unread_pending = 1
                memory.quarantined.add(decision.action)
                memory.read_only = True
                _ensure_needs_user(
                    CATEGORY_UNKNOWN, "unknown_quarantine",
                    result.reason or result.status,
                )
                steps.append(StepRecord(
                    decision.action, decision.reason, result.status, dry_run,
                    f"{decision.action}_unknown", result_reason=result.reason,
                ))
                idle_waits = 0
                continue
            if category in {CATEGORY_REVIEW, CATEGORY_USER_CONFIRM}:
                # 意图/人工判断或需用户确认：本类不重试、不越过到低优先级，需停机关联待审核。
                memory.unread_pending = 1
                memory.review_required = True
                _ensure_needs_user(
                    category, "review_required", result.reason or result.status,
                )
                steps.append(StepRecord(
                    decision.action, decision.reason, result.status, dry_run,
                    "review_required", result_reason=result.reason,
                ))
                return summary("review_required")
            # A：系统/执行问题，同轮有界重试；耗尽后转 needs_user 非静默停机。
            memory.unread_pending = 1
            memory.unread_incomplete = True
            memory.unread_retries += 1
            if memory.unread_retries > max_unread_retries:
                memory.review_required = True
                _ensure_needs_user(
                    CATEGORY_RETRYABLE, "retry_exhausted",
                    result.reason or result.status,
                    retries=memory.unread_retries,
                )
                steps.append(StepRecord(
                    decision.action, decision.reason, result.status, dry_run,
                    "unread_retry_exhausted", result_reason=result.reason,
                ))
                return summary("unread_incomplete")
            if result.status == "blocked" or result.reason == "device_busy":
                # 设备/资源忙：有界指数退避，避免无等待空转。
                sleep(min(30, 2 ** (memory.unread_retries - 1)))
            steps.append(StepRecord(
                decision.action, decision.reason, result.status, dry_run, None,
                result_reason=result.reason,
            ))
            idle_waits = 0
            continue

        steps.append(StepRecord(decision.action, decision.reason, result.status, dry_run,
                                None, result_reason=result.reason))
        if decision.action == "cleanup":
            memory.done_actions.add("cleanup")
        if decision.action == "new_jobs" and result.status == "partial":
            # 干净暂停（如时间预算/冷却）本轮不再重复派发，下轮按额度与冷却重新评估。
            memory.done_actions.add("new_jobs")
        idle_waits = 0

    return summary("unread_incomplete" if memory.unread_incomplete else "max_actions")
