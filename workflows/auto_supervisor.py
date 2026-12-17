"""自动工作 supervisor 的离线循环骨架。

只定义状态、执行请求/结果和循环；真正的设备执行由注入的 executor 完成。
unknown 或可能副作用会隔离该动作并切换到只读模式，不自动重试。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Protocol

from .auto_scheduler import (
    SchedulerDecision,
    SchedulerState,
    halt_reason_for,
    plan_next,
)

READ_ONLY_ACTIONS = frozenset({"cleanup"})
DEFAULT_UNREAD_REFRESH_SECONDS = 15 * 60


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
    quarantined: set[str] = field(default_factory=set)
    done_actions: set[str] = field(default_factory=set)
    read_only: bool = False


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
    clock: Clock = time.monotonic,
    sleep: Sleep = time.sleep,
) -> SupervisorSummary:
    """按优先级循环执行动作，直到上限、掉线或只读空闲。

    unknown/可能副作用：把该动作加入 quarantine，切换到只读模式，只继续
    cleanup dry-run；失败动作不再被选择。设备不可用或 halted 状态直接停机。
    """

    if max_actions <= 0:
        raise ValueError("max_actions must be positive")
    if max_idle_waits < 0:
        raise ValueError("max_idle_waits must be non-negative")
    memory = memory or SupervisorMemory()
    steps: list[StepRecord] = []
    executed = 0
    idle_waits = 0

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
            stop = _idle_stop(decision.reason)
            if stop is not None:
                return SupervisorSummary(
                    tuple(steps), stop, frozenset(memory.quarantined),
                    frozenset(memory.done_actions), memory.read_only,
                )
            if decision.next_wait_s > 0:
                sleep(decision.next_wait_s)
            idle_waits += 1
            if idle_waits >= max_idle_waits:
                return SupervisorSummary(
                    tuple(steps), "idle_limit", frozenset(memory.quarantined),
                    frozenset(memory.done_actions), memory.read_only,
                )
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
            steps.append(
                StepRecord(decision.action, decision.reason, result.status, dry_run, halt,
                           result_reason=result.reason)
            )
            # 用户选择“隔离该任务继续只读”：不重试失败动作，继续 cleanup dry-run。
            continue
        if result.status == "device_disconnected":
            steps.append(
                StepRecord(decision.action, decision.reason, result.status, dry_run, "device_disconnected",
                           result_reason=result.reason)
            )
            return SupervisorSummary(
                tuple(steps), "device_disconnected", frozenset(memory.quarantined),
                frozenset(memory.done_actions), memory.read_only,
            )
        steps.append(StepRecord(decision.action, decision.reason, result.status, dry_run, None,
                                result_reason=result.reason))
        if decision.action == "cleanup":
            memory.done_actions.add("cleanup")
        if decision.action == "new_jobs" and result.status == "partial":
            # 干净暂停（如时间预算/冷却）本轮不再重复派发，下轮按额度与冷却重新评估。
            memory.done_actions.add("new_jobs")
        if decision.action == "unread_messages":
            if result.status == "partial" and result.reason == "unread_budget_exhausted":
                # 仅时间预算耗尽且无 unknown 计数/未决动作时，保留未读触发以在同一轮续跑。
                memory.unread_pending = 1
            else:
                memory.unread_pending = 0
                memory.next_unread_check_at = clock() + memory.unread_refresh_s
        idle_waits = 0

    return SupervisorSummary(
        tuple(steps), "max_actions", frozenset(memory.quarantined),
        frozenset(memory.done_actions), memory.read_only,
    )
