"""自动工作调度策略：按优先级选择下一类任务，不执行设备或业务动作。

纯函数只依赖调用方提供的状态和现有七表只读查询；不新增表、不持有设备、不启动
工作流。未读优先于新职位，新职位优先于清理；没有可执行任务时返回等待建议。
"""

from __future__ import annotations

import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Literal

from database.models import LOCAL_TZ, now_local

from . import records

Action = Literal["unread_messages", "new_jobs", "cleanup", "idle"]

CLEANUP_INTERVAL_SECONDS = 24 * 3600
DEFAULT_IDLE_WAIT_SECONDS = 60
MAX_IDLE_WAIT_SECONDS = 300


def _non_negative_int(name: str, value: int) -> int:
    """校验非负整数，拒绝 bool、负数和非整数。"""

    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return value


@dataclass(frozen=True)
class SchedulerState:
    """调度器可见的一次性状态；由调用方从设备、最近扫描和数据库汇总。"""

    device_available: bool
    unread_pending: int = 0
    new_jobs_quota_remaining: int = 0
    new_jobs_cooldown_remaining_s: int = 0
    cleanup_due: bool = False
    halted_reason: str | None = None
    # 未读人工审核队列中尚未处理的待审核项数；大于 0 时不得越过到低优先级。
    review_pending: int = 0

    def __post_init__(self) -> None:
        """拒绝不合法的计数和布尔状态，避免负额度或负等待。"""

        if not isinstance(self.device_available, bool):
            raise ValueError("device_available must be a bool")
        _non_negative_int("unread_pending", self.unread_pending)
        _non_negative_int("new_jobs_quota_remaining", self.new_jobs_quota_remaining)
        _non_negative_int(
            "new_jobs_cooldown_remaining_s", self.new_jobs_cooldown_remaining_s
        )
        if not isinstance(self.cleanup_due, bool):
            raise ValueError("cleanup_due must be a bool")
        if self.halted_reason is not None and not isinstance(self.halted_reason, str):
            raise ValueError("halted_reason must be a string or None")
        _non_negative_int("review_pending", self.review_pending)


@dataclass(frozen=True)
class SchedulerDecision:
    """一次只读决策；action 为下一类任务，next_wait_s 供调用方空闲等待。"""

    action: Action
    reason: str
    next_wait_s: int
    halted_reason: str | None = None


def plan_next(
    state: SchedulerState,
    *,
    skip: frozenset[str] = frozenset(),
    read_only: bool = False,
) -> SchedulerDecision:
    """按严格优先级和 work-conserving 规则选择下一类任务。

    unknown 停机状态优先；设备不可用时不选择任务。设备可用且未读积压时总是先
    处理未读；未读为空后才考虑新职位，新职位不可用（额度或冷却）时用清理填空。
    ``skip`` 用于隔离已失败动作；``read_only`` 只允许 cleanup（由调用方以 dry-run
    执行），不重新打开会话或发送。
    """

    if state.halted_reason:
        return SchedulerDecision("idle", "halted", 0, state.halted_reason)
    if not state.device_available:
        return SchedulerDecision("idle", "device_unavailable", 30)
    unread_pending = 0 if "unread_messages" in skip else state.unread_pending
    quota_remaining = 0 if "new_jobs" in skip else state.new_jobs_quota_remaining
    cleanup_due = state.cleanup_due and "cleanup" not in skip
    if read_only:
        if cleanup_due:
            return SchedulerDecision("cleanup", "cleanup_due_read_only", 0)
        return SchedulerDecision("idle", "read_only_idle", DEFAULT_IDLE_WAIT_SECONDS)
    if state.review_pending > 0:
        # 存在待人工审核项：停在当前批次等待用户处理，不越过到未读/新职位/清理。
        return SchedulerDecision("idle", "review_pending", 0)
    if unread_pending > 0:
        return SchedulerDecision("unread_messages", "unread_pending", 0)
    if quota_remaining > 0 and state.new_jobs_cooldown_remaining_s <= 0:
        return SchedulerDecision("new_jobs", "new_jobs_eligible", 0)
    if cleanup_due:
        return SchedulerDecision("cleanup", "cleanup_due", 0)
    if quota_remaining > 0:
        wait = min(state.new_jobs_cooldown_remaining_s, MAX_IDLE_WAIT_SECONDS)
        return SchedulerDecision("idle", "new_jobs_cooldown", max(1, wait))
    return SchedulerDecision("idle", "no_eligible_work", DEFAULT_IDLE_WAIT_SECONDS)


def halt_reason_for(
    action: str, status: str, *, effect_may_have_occurred: bool = False
) -> str | None:
    """把 unknown 或可能已发生副作用的结果转换为停机原因；调用方不得重试。"""

    if status == "unknown" or effect_may_have_occurred:
        return f"{action}_unknown"
    return None


def _last_cleanup_at(conn: sqlite3.Connection) -> datetime | None:
    """读取最近一次清理运行的结束时间；无记录或格式非法时返回 None。"""

    row = conn.execute(
        """SELECT ended_at FROM operation_records
           WHERE workflow_id = 'message_cleanup' AND ended_at IS NOT NULL
           ORDER BY ended_at DESC LIMIT 1"""
    ).fetchone()
    if not row:
        return None
    try:
        moment = datetime.fromisoformat(str(row[0]).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=LOCAL_TZ)


def state_from_records(
    conn: sqlite3.Connection,
    *,
    device_available: bool,
    unread_pending: int,
    daily_limit: int,
    cooldown_minutes: int,
    now: datetime | None = None,
    cleanup_interval_s: int = CLEANUP_INTERVAL_SECONDS,
    review_pending: int = 0,
) -> SchedulerState:
    """从现有七表只读计算额度、冷却和清理到期，不写库、不访问设备。"""

    moment = now or now_local()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=LOCAL_TZ)
    used_today = records.completed_at_local_day(conn, moment)
    cooldown = records.cooldown_remaining_seconds(conn, cooldown_minutes, moment)
    last_cleanup = _last_cleanup_at(conn)
    cleanup_due = (
        last_cleanup is None
        or (moment - last_cleanup).total_seconds() >= cleanup_interval_s
    )
    return SchedulerState(
        device_available=device_available,
        unread_pending=unread_pending,
        new_jobs_quota_remaining=max(0, daily_limit - used_today),
        new_jobs_cooldown_remaining_s=cooldown,
        cleanup_due=cleanup_due,
        review_pending=review_pending,
    )


def state_dict(state: SchedulerState) -> dict:
    """返回可直接写入脱敏 JSON 的状态字段。"""

    return asdict(state)
