"""实现 BOSS 会话清理的保守判定、只读 dry-run 扫描与有删除副作用的清理批次。

只读纯函数和工作流复用 B3 列表读取/滚动；删除批次额外复用 B4 会话删除动作和
`records` 的消息清理派发预留/审计接口，在已读列表内逐屏定位、先审计再删除，
unknown 立即停止。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time as datetime_time, timedelta
from pathlib import Path
from typing import Any, TYPE_CHECKING
from zoneinfo import ZoneInfo

from actions.boss.messages import (
    ConversationFilterMode,
    ConversationKind,
    ConversationRef,
    ConversationSummary,
)
from actions.boss.types import BossActionError, DeleteConversationResult, ListPage, PageState
from actions.device.trace import trace_unavailable_marker
from workflows import monitor

if TYPE_CHECKING:
    from workflows.context import RunContext


SHANGHAI = ZoneInfo("Asia/Shanghai")

_BUDGET_TIMEOUT_TOLERANCE_S = 0.05

_EXACT_TIME_RE = re.compile(r"(?P<hour>\d{1,2}):(?P<minute>\d{2})")
_RELATIVE_TIME_RE = re.compile(
    r"(?P<day>今天|昨天|前天)\s*(?P<hour>\d{1,2}):(?P<minute>\d{2})"
)
_WEEKDAY_RE = re.compile(r"(?:星期|周)(?P<day>[一二三四五六日天])")
_MONTH_DAY_RE = re.compile(r"(?P<month>\d{1,2})月(?P<day>\d{1,2})日")
_DATE_RE = re.compile(
    r"(?P<year>\d{4})(?P<separator>[-/])"
    r"(?P<month>\d{1,2})(?P=separator)(?P<day>\d{1,2})"
)
_WEEKDAYS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7, "天": 7}

STATUSES = (
    "unsupported_kind",
    "timestamp_unknown",
    "too_recent",
    "identity_incomplete",
    "identity_ambiguous",
    "unread_unknown",
    "pending_unread",
    "eligible",
)
_STATUS_RANK = {status: rank for rank, status in enumerate(STATUSES)}


def _target_hash(key: tuple[str, ...]) -> str:
    """把会话身份键收敛为不可逆短哈希，供事件关联且不暴露姓名/公司/职位。"""

    return hashlib.sha256("|".join(key).encode("utf-8")).hexdigest()[:16]


def _emit(journal: Any, event: str, **fields: Any) -> None:
    """写入一条脱敏清理事件；任何异常都被吞掉，绝不改变清理结果。"""

    if journal is None:
        return
    try:
        journal.emit(event, workflow="message_cleanup", **fields)
    except Exception:
        return


def _is_budget_timeout(error: BaseException, deadline: float) -> bool:
    """区分总预算耗尽的 B3 timeout 与未到总期限的设备/动作异常。

    只有 timeout 且已到达（含容差）总截止时刻才视为预算耗尽；其余异常必须继续
    向上抛出，避免把设备抖动或页面错误当成正常扫描收尾。
    """

    return (
        isinstance(error, BossActionError)
        and error.reason == "timeout"
        and time.monotonic() >= deadline - _BUDGET_TIMEOUT_TOLERANCE_S
    )


@dataclass(frozen=True)
class ConversationTime:
    """保存会话最后活动时间的保守上界和可审计精度，不保留原始聊天文本。"""

    upper_bound: datetime | None
    precision: str
    evidence: str


@dataclass
class _ScanState:
    """保存跨视口去重后的候选状态、计数和筛选观察结果。"""

    outcomes: dict[tuple[str, ...], str] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=lambda: {status: 0 for status in STATUSES})
    complete_identities: set[tuple[str, ...]] = field(default_factory=set)
    filter_seen_active: bool = False
    filter_seen_unknown: bool = False
    filter_active: bool | None = None
    page: PageState | None = None
    screens: int = 0


def _shanghai_time(value: datetime | None = None) -> datetime:
    """把采样时间固定转换到 Asia/Shanghai；无时区输入按上海本地时间解释。"""

    if value is None:
        return datetime.now(SHANGHAI)
    if value.tzinfo is None:
        return value.replace(tzinfo=SHANGHAI)
    return value.astimezone(SHANGHAI)


def _day_end(value: date) -> datetime:
    """返回指定上海日期不含微秒的 23:59:59 保守上界。"""

    return datetime.combine(value, datetime_time(23, 59, 59), tzinfo=SHANGHAI)


def _relative_time(value: str, now: datetime) -> datetime | None:
    """解析相对日期附带的时分，并以该分钟的最后一秒作为保守上界。"""

    match = _RELATIVE_TIME_RE.fullmatch(value)
    if match is None:
        return None
    hour = int(match.group("hour"))
    minute = int(match.group("minute"))
    if hour > 23 or minute > 59:
        return None
    offset = {"今天": 0, "昨天": 1, "前天": 2}[match.group("day")]
    target = now.date() - timedelta(days=offset)
    return datetime.combine(target, datetime_time(hour, minute, 59), tzinfo=SHANGHAI)


def parse_conversation_time(
    text: str | None, *, now: datetime | None = None
) -> ConversationTime:
    """把消息列表时间原文解析为保守上界；无法证明或未来日期返回 unknown。"""

    sampled = _shanghai_time(now)
    if not isinstance(text, str):
        return ConversationTime(None, "unknown", "timestamp_text_missing")
    value = " ".join(text.strip().split())
    if not value:
        return ConversationTime(None, "unknown", "timestamp_text_empty")
    if value == "刚刚":
        return ConversationTime(sampled, "instant", "just_now")
    if _EXACT_TIME_RE.fullmatch(value):
        return ConversationTime(None, "unknown", "time_without_date")
    if value == "今天":
        return ConversationTime(_day_end(sampled.date()), "day", "relative_today")
    if value == "昨天" or value == "前天":
        offset = 1 if value == "昨天" else 2
        return ConversationTime(
            _day_end(sampled.date() - timedelta(days=offset)), "day", f"relative_{offset}d"
        )
    relative = _relative_time(value, sampled)
    if relative is not None:
        return ConversationTime(relative, "minute", "relative_day_with_time")
    weekday_match = _WEEKDAY_RE.fullmatch(value)
    if weekday_match is not None:
        target_weekday = _WEEKDAYS[weekday_match.group("day")]
        offset = (sampled.isoweekday() - target_weekday) % 7
        return ConversationTime(
            _day_end(sampled.date() - timedelta(days=offset)), "day", "weekday"
        )
    month_day_match = _MONTH_DAY_RE.fullmatch(value)
    if month_day_match is not None:
        month = int(month_day_match.group("month"))
        day = int(month_day_match.group("day"))
        for year in range(sampled.year, 0, -1):
            try:
                candidate = date(year, month, day)
            except ValueError:
                continue
            if candidate <= sampled.date():
                return ConversationTime(_day_end(candidate), "day", "month_day")
        return ConversationTime(None, "unknown", "month_day_invalid_or_future")
    date_match = _DATE_RE.fullmatch(value)
    if date_match is not None:
        try:
            candidate = date(
                int(date_match.group("year")),
                int(date_match.group("month")),
                int(date_match.group("day")),
            )
        except ValueError:
            return ConversationTime(None, "unknown", "date_invalid")
        if candidate > sampled.date():
            return ConversationTime(None, "unknown", "date_future")
        return ConversationTime(_day_end(candidate), "day", "absolute_date")
    return ConversationTime(None, "unknown", "timestamp_unsupported")


def cleanup_cutoff(now: datetime, days: int) -> datetime:
    """按上海时区和严格 N 个 24 小时计算本次清理截止时间。"""

    if type(days) is not int or days <= 0:
        raise ValueError("cleanup days must be a positive integer")
    return _shanghai_time(now) - timedelta(days=days)


def is_cleanup_eligible(value: ConversationTime, cutoff: datetime) -> bool:
    """只有完整时间上界严格早于截止时间时才允许进入候选。"""

    if value.upper_bound is None:
        return False
    return _shanghai_time(value.upper_bound) < _shanghai_time(cutoff)


def _normalized_field(value: str | None) -> str | None:
    """去除可见身份字段首尾及重复空白；空值不作为身份证据。"""

    if not isinstance(value, str):
        return None
    normalized = " ".join(value.split())
    return normalized or None


def _reference_identity(ref: ConversationRef) -> tuple[str, ...] | None:
    """从会话引用生成跨视口重叠键，不包含位置或预览文本。"""

    stable_id = _normalized_field(ref.stable_id)
    if stable_id is not None:
        return ("stable_id", stable_id)
    contact = _normalized_field(ref.contact)
    company = _normalized_field(ref.company)
    job = _normalized_field(ref.job)
    if contact is None or company is None or job is None:
        return None
    return ("fields", contact, company, job)


def cleanup_identity(summary: ConversationSummary) -> tuple[str, ...] | None:
    """优先用平台稳定 ID，否则要求类型、联系人、公司和职位完整一致。"""

    stable_id = _normalized_field(summary.ref.stable_id)
    if stable_id is not None:
        return ("stable_id", stable_id)
    contact = _normalized_field(summary.ref.contact)
    company = _normalized_field(summary.ref.company)
    job = _normalized_field(summary.ref.job)
    if contact is None or company is None or job is None:
        return None
    return ("fields", summary.kind.value, contact, company, job)


def _scan_identity(summary: ConversationSummary) -> tuple[str, ...]:
    """生成只用于跨视口统计去重的键，不把不完整身份升级为删除身份。"""

    identity = cleanup_identity(summary)
    if identity is not None:
        return identity
    return (
        "incomplete",
        summary.kind.value,
        _normalized_field(summary.ref.contact) or "",
        _normalized_field(summary.ref.company) or "",
        _normalized_field(summary.ref.job) or "",
    )


def _freeze_identity(ref: ConversationRef) -> ConversationRef:
    """把会话引用裁剪为可跨视口重新定位的只读身份，不保留坐标或歧义状态。"""

    return ConversationRef(
        stable_id=_normalized_field(ref.stable_id),
        contact=_normalized_field(ref.contact),
        company=_normalized_field(ref.company),
        job=_normalized_field(ref.job),
        locator=None,
        identity_ambiguous=False,
    )


def classify_cleanup_candidate(
    summary: ConversationSummary,
    *,
    now: datetime,
    cutoff: datetime,
    identity_ambiguous: bool = False,
) -> str:
    """按固定优先级判断候选状态，任何证据缺口都不会落入 eligible。"""

    if summary.kind is not ConversationKind.HR:
        return "unsupported_kind"
    conversation_time = parse_conversation_time(summary.timestamp_text, now=now)
    if conversation_time.upper_bound is None:
        return "timestamp_unknown"
    if not is_cleanup_eligible(conversation_time, cutoff):
        return "too_recent"
    identity = cleanup_identity(summary)
    if summary.ref.identity_ambiguous or identity_ambiguous:
        return "identity_ambiguous"
    if identity is None:
        return "identity_incomplete"
    if summary.unread is None:
        return "unread_unknown"
    if summary.unread:
        return "pending_unread"
    return "eligible"


def _assume_read(summary: ConversationSummary) -> ConversationSummary:
    """已读列表内把角标未知视为已读，但保留显式未读分行的保守跳过。

    “已读”筛选本身证明列表成员是我方已读；角标未识别不再阻断删除，但显式
    `unread=True` 与筛选矛盾，仍按未读保留。
    """

    if summary.unread is True:
        return summary
    if summary.unread is False:
        return summary
    return replace(summary, unread=False)


def _merge_status(first: str, second: str) -> str:
    """同一会话多次出现时保留更保守的候选状态。"""

    return first if _STATUS_RANK[first] <= _STATUS_RANK[second] else second


def _record_outcome(state: _ScanState, key: tuple[str, ...], status: str) -> bool:
    """记录一个会话状态并维护计数；返回是否为本轮新增唯一会话。"""

    existing = state.outcomes.get(key)
    if existing is None:
        state.outcomes[key] = status
        state.counts[status] += 1
        return True
    merged = _merge_status(existing, status)
    if merged != existing:
        state.counts[existing] -= 1
        state.counts[merged] += 1
        state.outcomes[key] = merged
    return False


def _observe_filter(state: _ScanState, page: ListPage[ConversationSummary]) -> None:
    """记录一页的筛选事实；向上/向下任何阶段的筛选变化或未知都不得丢失。"""

    state.page = page.page or state.page
    state.filter_active = page.filter_active
    if page.filter_active is True:
        state.filter_seen_active = True
    elif page.filter_active is None:
        state.filter_seen_unknown = True


def _consume_page(
    state: _ScanState,
    page: ListPage[ConversationSummary],
    *,
    now: datetime,
    cutoff: datetime,
    assume_read: bool = False,
    journal: Any = None,
) -> None:
    """把一页会话合并到跨视口状态并按唯一身份保守去重。

    `assume_read` 仅由已读筛选后的删除批次开启，用于把角标未知视为已读。
    `journal` 存在时按页序号发 `scan.screen`、按行发脱敏 `candidate`（仅身份哈希
    与是否超期），事件写入失败不影响统计。
    """

    _observe_filter(state, page)
    if journal is not None:
        state.screens += 1
        _emit(
            journal,
            "scan.screen",
            count=state.screens,
            status=("bottom" if page.bottom_reached is True else "continue"),
        )
    complete_identities = tuple(cleanup_identity(item) for item in page.items)
    reference_identities = tuple(_reference_identity(item.ref) for item in page.items)
    overlap_identities = {
        identity
        for ref in page.overlap_refs
        if isinstance(ref, ConversationRef)
        if (identity := _reference_identity(ref)) is not None
    }
    within_page_duplicates = {
        identity
        for identity in complete_identities
        if identity is not None and complete_identities.count(identity) > 1
    }
    for item, identity, reference_identity in zip(
        page.items, complete_identities, reference_identities
    ):
        ambiguous = identity is not None and (
            identity in within_page_duplicates
            or (
                identity in state.complete_identities
                and reference_identity not in overlap_identities
            )
        )
        evaluated = _assume_read(item) if assume_read else item
        status = classify_cleanup_candidate(
            evaluated,
            now=now,
            cutoff=cutoff,
            identity_ambiguous=ambiguous,
        )
        if journal is not None:
            _emit(
                journal,
                "candidate",
                action=_target_hash(_scan_identity(item)),
                status=("expired" if status == "eligible" else "not_eligible"),
                reason=status,
            )
        _record_outcome(state, _scan_identity(item), status)
    state.complete_identities.update(
        identity for identity in complete_identities if identity is not None
    )


def _consume_confirmed(
    state: _ScanState,
    pages: list[ListPage[ConversationSummary]],
    *,
    now: datetime,
    cutoff: datetime,
    assume_read: bool = False,
    journal: Any = None,
) -> None:
    """按读取顺序把预算截止前已确认的视口计入统计，身份去重避免重复计数。

    只在向上定位阶段预算耗尽时使用：此时没有后续向下遍历，必须保留已确认
    视口的候选；初始页也可能就是最后可用页，只在此处计一次。
    """

    for page in pages:
        _consume_page(
            state, page, now=now, cutoff=cutoff, assume_read=assume_read,
            journal=journal,
        )


def _result(
    *,
    operation_id: str,
    cleanup_days: int,
    scan_complete: bool,
    scan_reason: str,
    state: _ScanState,
) -> dict[str, Any]:
    """构造只含计数、扫描范围和停止原因的脱敏 dry-run 结果。"""

    counts = state.counts
    return {
        "workflow": "message_cleanup",
        "operation_id": operation_id,
        "status": "completed",
        "reason": None,
        "dry_run": True,
        "cleanup_days": cleanup_days,
        "scan_complete": scan_complete,
        "scan_reason": scan_reason,
        "scanned_conversations": len(state.outcomes),
        "eligible_conversations": counts["eligible"],
        "deleted": 0,
        "skipped_recent": counts["too_recent"],
        "skipped_timestamp_unknown": counts["timestamp_unknown"],
        "skipped_identity_incomplete": counts["identity_incomplete"],
        "skipped_identity_ambiguous": counts["identity_ambiguous"],
        "skipped_unsupported_kind": counts["unsupported_kind"],
        "pending_unread": counts["pending_unread"],
        "unread_unknown": counts["unread_unknown"],
        "not_performed": counts["eligible"],
        "unknown": 0,
        "filter_active": state.filter_active,
        "final_page": state.page.kind.value if state.page is not None else "unknown",
    }


def _failure(operation_id: str, reason: str, *, cleanup_days: int = 0) -> dict[str, Any]:
    """构造不含设备文本或路径的清理失败摘要。"""

    return {
        "workflow": "message_cleanup",
        "operation_id": operation_id,
        "status": "failed",
        "reason": reason,
        "dry_run": True,
        "cleanup_days": cleanup_days,
        "scan_complete": False,
        "scan_reason": "failed",
        "scanned_conversations": 0,
        "eligible_conversations": 0,
        "deleted": 0,
        "skipped_recent": 0,
        "skipped_timestamp_unknown": 0,
        "skipped_identity_incomplete": 0,
        "skipped_identity_ambiguous": 0,
        "skipped_unsupported_kind": 0,
        "pending_unread": 0,
        "unread_unknown": 0,
        "not_performed": 0,
        "unknown": 0,
        "filter_active": None,
        "final_page": "unknown",
    }


def _scroll_to_top(
    actions: Any,
    state: _ScanState,
    current: ListPage[ConversationSummary],
    *,
    deadline: float,
    now: datetime,
    cutoff: datetime,
    assume_read: bool = False,
    journal: Any = None,
) -> tuple[ListPage[ConversationSummary], bool, bool]:
    """只向上移动到已证明的顶部，不消费页码；返回视口、顶部证据和预算耗尽状态。

    只有显式顶部标记才证明到顶；单次向上 `changed=False` 只说明这次手势没有
    移动视口（可能是中间手势未生效），不能据此断言已在列表顶部，因此保守返回未证明。
    向上阶段每页都记录筛选事实，避免中途筛选切换或未知被丢弃。

    向上阶段预算耗尽时不会再向下遍历，因此把已确认的上行视口全部计入，避免
    预算截止丢失计数；初始页也可能就是最后可用页，在此只计一次，调用方不得
    再重复消费。未到总期限或非 timeout 的设备/动作异常仍向上抛出。
    """

    _observe_filter(state, current)
    confirmed = [current]
    seen: set[str] = set()
    if current.viewport_id is not None:
        seen.add(current.viewport_id)
    while current.top_reached is not True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _consume_confirmed(
                state, confirmed, now=now, cutoff=cutoff, assume_read=assume_read,
                journal=journal,
            )
            return current, False, True
        try:
            following = actions.scroll_conversations(
                "up", timeout_s=remaining, before=current,
            )
        except BossActionError as error:
            if not _is_budget_timeout(error, deadline):
                raise
            _consume_confirmed(
                state, confirmed, now=now, cutoff=cutoff, assume_read=assume_read,
                journal=journal,
            )
            return current, False, True
        _observe_filter(state, following)
        if following.changed is False:
            return following, False, False
        if following.viewport_id is not None:
            if following.viewport_id in seen:
                return following, False, False
            seen.add(following.viewport_id)
        confirmed.append(following)
        current = following
    return current, True, False


def _scroll_to_bottom(
    actions: Any,
    state: _ScanState,
    current: ListPage[ConversationSummary],
    *,
    deadline: float,
    now: datetime,
    cutoff: datetime,
    assume_read: bool = False,
    journal: Any = None,
) -> tuple[ListPage[ConversationSummary], bool, bool, bool, bool]:
    """从已证顶部向下逐屏遍历；用相邻视口共享身份证明无断档。

    返回最新视口、底部证据、是否观察到断档、是否无进展停止、是否预算耗尽。
    向下阶段已逐屏消费；总截止的 timeout 保留已消费计数并标记预算耗尽，
    未到总期限或非 timeout 的设备/动作异常仍向上抛出。
    """

    gap = False
    while current.bottom_reached is not True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return current, False, gap, False, True
        previous = current
        try:
            following = actions.scroll_conversations(
                "down", timeout_s=remaining, before=current,
            )
        except BossActionError as error:
            if not _is_budget_timeout(error, deadline):
                raise
            return current, False, gap, False, True
        _consume_page(
            state, following, now=now, cutoff=cutoff, assume_read=assume_read,
            journal=journal,
        )
        unchanged = following.changed is False or (
            previous.viewport_id is not None
            and following.viewport_id == previous.viewport_id
        )
        if unchanged:
            return following, following.bottom_reached is True, gap, (
                following.bottom_reached is not True
            ), False
        if not following.overlap_refs:
            gap = True
        current = following
    return current, True, gap, False, False


def run_message_cleanup(
    actions: Any,
    *,
    deletion_days: int,
    dry_run: bool,
    operation_id: str,
    timeout_s: float,
    now: datetime | None = None,
) -> dict[str, Any]:
    """扫描消息列表并返回脱敏候选计数；非 dry-run 在访问设备前明确拒绝。"""

    if not dry_run:
        return {
            "workflow": "message_cleanup",
            "operation_id": operation_id,
            "status": "failed",
            "reason": "deletion_not_calibrated",
            "dry_run": False,
        }
    if type(deletion_days) is not int or deletion_days <= 0:
        return _failure(operation_id, "cleanup_days_invalid")
    if (
        isinstance(timeout_s, bool)
        or not isinstance(timeout_s, (int, float))
        or not math.isfinite(timeout_s)
        or timeout_s <= 0
    ):
        return _failure(operation_id, "timeout_invalid", cleanup_days=deletion_days)

    sampled_now = _shanghai_time(now)
    cutoff = cleanup_cutoff(sampled_now, deletion_days)
    deadline = time.monotonic() + float(timeout_s)
    state = _ScanState()
    try:
        journal = monitor.journal_for(operation_id)
        owns_journal = monitor.current_journal() is None
    except Exception:
        journal = None
        owns_journal = False
    device_trace = getattr(getattr(actions, "device", None), "trace", None)
    monitor.note_device_trace(journal, device_trace)
    if owns_journal:
        _emit(journal, "run.start", status="running")

    def _finish(result: dict[str, Any]) -> dict[str, Any]:
        """写入 summary（以及独立运行时的 run.end）后返回扫描结果。"""

        monitor.note_device_trace(journal, device_trace)
        _emit(
            journal, "summary", status=result.get("status"), reason=result.get("reason"),
            count=int(result.get("eligible_conversations") or 0),
        )
        if owns_journal:
            _emit(
                journal, "run.end", status=result.get("status"),
                reason=result.get("reason"),
                count=int(result.get("eligible_conversations") or 0),
            )
        return result

    def _budget_result() -> dict[str, Any]:
        """返回预算耗尽时保留已确认计数的不完整扫描结果。"""

        return _result(
            operation_id=operation_id,
            cleanup_days=deletion_days,
            scan_complete=False,
            scan_reason="budget_exhausted",
            state=state,
        )

    try:
        opened = actions.open_messages(timeout_s=float(timeout_s))
    except BossActionError as error:
        _emit(journal, "open_messages", status="failed", reason=error.reason)
        if not _is_budget_timeout(error, deadline):
            raise
        return _finish(_budget_result())
    _emit(journal, "open_messages", status="ok")
    state.page = opened
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return _finish(_budget_result())

    try:
        current = actions.read_conversation_list(timeout_s=remaining)
    except BossActionError as error:
        if not _is_budget_timeout(error, deadline):
            raise
        return _finish(_budget_result())

    current, top_proven, budget_exhausted = _scroll_to_top(
        actions, state, current, deadline=deadline, now=sampled_now, cutoff=cutoff,
        journal=journal,
    )
    if not budget_exhausted:
        _consume_page(
            state, current, now=sampled_now, cutoff=cutoff, journal=journal,
        )
    gap = False
    no_progress = False
    if not budget_exhausted:
        current, bottom_proven, gap, no_progress, budget_exhausted = _scroll_to_bottom(
            actions, state, current, deadline=deadline, now=sampled_now, cutoff=cutoff,
            journal=journal,
        )
    else:
        bottom_proven = False

    if state.filter_seen_active:
        scan_reason = "filter_active"
    elif state.filter_seen_unknown:
        scan_reason = "filter_unknown"
    elif budget_exhausted:
        scan_reason = "budget_exhausted"
    elif not top_proven:
        scan_reason = "top_not_reached"
    elif gap:
        scan_reason = "viewport_gap"
    elif no_progress:
        scan_reason = "no_progress"
    elif not bottom_proven:
        scan_reason = "bottom_not_reached"
    else:
        scan_reason = "complete"
    scan_complete = scan_reason == "complete"
    return _finish(_result(
        operation_id=operation_id,
        cleanup_days=deletion_days,
        scan_complete=scan_complete,
        scan_reason=scan_reason,
        state=state,
    ))


@dataclass
class _DeleteState:
    """保存有删除副作用批次的计数、证据引用和停止事实。"""

    scan: _ScanState = field(default_factory=_ScanState)
    scanned: int = 0
    eligible: int = 0
    deleted: int = 0
    not_performed: int = 0
    unknown: int = 0
    audit_failed: int = 0
    filter_applied: bool | None = None
    filter_restore_failed: bool = False
    evidence_ref: str | None = None
    run_id: str = ""
    stop_reason: str | None = None


class _EvidenceWriter:
    """把单个删除候选的 before/menu/confirm/after 截图、XML 与前台写入忽略目录。"""

    def __init__(self, run_dir: Path | None, run_id: str) -> None:
        """记录本次运行证据根目录与用于相对引用的运行标识。"""

        self.run_dir = run_dir
        self.run_id = run_id
        self._manifest: list[dict[str, Any]] = []

    @staticmethod
    def _safe_key(target_key: str | None) -> str:
        """把不可逆短键收敛为安全目录名，缺失时使用固定占位。"""

        if isinstance(target_key, str) and len(target_key) == 16 and all(
            character in "0123456789abcdef" for character in target_key
        ):
            return target_key
        return "unknown-target"

    def _write(self, directory: Path, name: str, data: str | bytes) -> bool:
        """写入单个证据文件；目录或权限错误返回 False 而不中断删除流程。"""

        try:
            directory.mkdir(parents=True, exist_ok=True)
            target = directory / name
            if isinstance(data, bytes):
                target.write_bytes(data)
            else:
                target.write_text(data, encoding="utf-8")
            return True
        except OSError:
            return False

    def capture(self, result: DeleteConversationResult) -> str | None:
        """保存一个候选的四阶段配对证据，返回本次运行的相对引用。"""

        if self.run_dir is None:
            return None
        directory = self.run_dir / self._safe_key(result.target_key)
        wrote = False
        for phase in ("before", "menu", "confirmation", "after"):
            evidence = getattr(result, phase)
            if evidence is None:
                continue
            wrote = self._write(directory, f"{phase}-ui.xml", evidence.ui_xml) or wrote
            if evidence.screenshot:
                wrote = self._write(directory, f"{phase}-screen.png", evidence.screenshot) or wrote
            foreground = {
                "page_kind": evidence.page.kind.value,
                "package": evidence.page.package,
                "activity": evidence.page.activity,
            }
            wrote = self._write(
                directory, f"{phase}-foreground.json",
                json.dumps(foreground, ensure_ascii=False, sort_keys=True),
            ) or wrote
        if not wrote:
            return None
        self._manifest.append({
            "run_id": self.run_id,
            "target_key": self._safe_key(result.target_key),
            "status": result.status,
            "reason": result.reason,
            "confirm_clicks": result.confirm_clicks,
            "effect_may_have_occurred": result.effect_may_have_occurred,
        })
        self._write(
            self.run_dir, "manifest.json",
            json.dumps(self._manifest, ensure_ascii=False, sort_keys=True, indent=2),
        )
        return f"{self.run_id}/{self._safe_key(result.target_key)}"


def _evidence_run_id(operation_id: str, now: datetime) -> str:
    """由采样时间和操作指纹派生本机运行目录名，不含设备或用户数据。"""

    return f"{now.strftime('%Y%m%d-%H%M%S')}-{operation_id[-8:]}"


def _delete_result(
    *,
    operation_id: str,
    status: str,
    reason: str | None,
    cleanup_days: int,
    state: _DeleteState,
    scan_complete: bool,
    scan_reason: str,
) -> dict[str, Any]:
    """构造只含脱敏计数、停止原因和相对证据引用的删除批次结果。"""

    counts = state.scan.counts
    return {
        "workflow": "message_cleanup",
        "operation_id": operation_id,
        "status": status,
        "reason": reason,
        "dry_run": False,
        "cleanup_days": cleanup_days,
        "filter_applied": state.filter_applied,
        "scan_complete": scan_complete,
        "scan_reason": scan_reason,
        "scanned_conversations": state.scanned,
        "eligible_conversations": state.eligible,
        "deleted": state.deleted,
        "skipped_recent": counts["too_recent"],
        "skipped_timestamp_unknown": counts["timestamp_unknown"],
        "skipped_identity_incomplete": counts["identity_incomplete"],
        "skipped_identity_ambiguous": counts["identity_ambiguous"],
        "skipped_unsupported_kind": counts["unsupported_kind"],
        "pending_unread": counts["pending_unread"],
        "unread_unknown": counts["unread_unknown"],
        # 逐屏定位删除不再先全量扫描再回头重定位，该字段保留为固定 0 以兼容输出。
        "relocated_skipped": 0,
        "not_performed": state.not_performed,
        "unknown": state.unknown,
        "audit_failed": state.audit_failed,
        "filter_restore_failed": state.filter_restore_failed,
        "final_page": (
            state.scan.page.kind.value if state.scan.page is not None else "unknown"
        ),
        "evidence_ref": state.evidence_ref,
    }


def _delete_failure(
    operation_id: str, reason: str, *, cleanup_days: int = 0, state: _DeleteState | None = None,
) -> dict[str, Any]:
    """构造删除批次在设备动作前的失败摘要，不含设备文本或本机路径。"""

    return _delete_result(
        operation_id=operation_id,
        status="failed",
        reason=reason,
        cleanup_days=cleanup_days,
        state=state or _DeleteState(),
        scan_complete=False,
        scan_reason="failed",
    )


def _read_filter_active(page: ListPage[ConversationSummary]) -> bool:
    """判断当前视口是否仍明确处于“已读”筛选结果。"""

    return (
        page.filter_active is True
        and page.filter_source == ConversationFilterMode.READ.value
    )


def _collect_screen_candidates(
    page: ListPage[ConversationSummary],
    state: _DeleteState,
    *,
    now: datetime,
    cutoff: datetime,
    journal: Any = None,
    screen_index: int = 0,
    emit_screen: bool = False,
) -> list[tuple[tuple[str, ...], ConversationRef]]:
    """记录一屏候选状态，并按行顺序返回本屏可立即删除的唯一目标。

    只在当前视口内判断身份唯一：同一身份出现两行时记为 `identity_ambiguous`
    而不进入候选。跨屏重复不阻断删除，因为 B4 删除动作会在最新 XML 上再次
    要求唯一，失败即按停止合同处理。返回的引用已去掉坐标，供动作层重定位。
    `journal` 存在时按行发脱敏 `candidate`（仅身份哈希与是否超期）；`emit_screen`
    仅在该视口首次出现时为真，避免删除后重读同一视口重复记录 `scan.screen`。
    """

    identities = [cleanup_identity(item) for item in page.items]
    occurrences: dict[tuple[str, ...], int] = {}
    for identity in identities:
        if identity is not None:
            occurrences[identity] = occurrences.get(identity, 0) + 1
    if journal is not None and emit_screen:
        _emit(
            journal,
            "scan.screen",
            count=screen_index,
            status=("bottom" if page.bottom_reached is True else "continue"),
        )
    candidates: list[tuple[tuple[str, ...], ConversationRef]] = []
    for item, identity in zip(page.items, identities):
        ambiguous = identity is not None and occurrences[identity] > 1
        status = classify_cleanup_candidate(
            _assume_read(item), now=now, cutoff=cutoff, identity_ambiguous=ambiguous,
        )
        if journal is not None:
            _emit(
                journal,
                "candidate",
                action=_target_hash(_scan_identity(item)),
                status=("expired" if status == "eligible" else "not_eligible"),
                reason=status,
            )
        _record_outcome(state.scan, _scan_identity(item), status)
        if status == "eligible" and identity is not None:
            candidates.append((identity, _freeze_identity(item.ref)))
    return candidates


def _settled_result(*, top_proven: bool, gap: bool) -> tuple[bool, str]:
    """向下遍历到边界时判断能否声明完整扫描。

    删除批次不再上滑到顶：应用“已读”筛选后的首个视口就是唯一起点。只有该起始页
    自带 B3 显式顶部标记（`top_reached=True`）才算顶部已证明；否则保守返回新原因
    `top_not_verified`，与 dry-run 上滑未到顶的 `top_not_reached` 区分。
    """

    if not top_proven:
        return False, "top_not_verified"
    if gap:
        return False, "viewport_gap"
    return True, "complete"


def _delete_by_screen(
    ctx: "RunContext",
    actions: Any,
    state: _DeleteState,
    writer: _EvidenceWriter,
    current: ListPage[ConversationSummary],
    *,
    deadline: float,
    now: datetime,
    cutoff: datetime,
    cleanup_days: int,
    journal: Any = None,
) -> tuple[bool, str]:
    """在已读列表内逐屏定位并删除，返回 `(scan_complete, scan_reason)`。

    `current` 是应用“已读”筛选后刚读取的结果页，直接复用以免重复读取。平台行为：
    应用“已读”筛选后列表停在顶部，向下滚动保持筛选，向上滚动会清除筛选。因此这里
    不再上滑到顶，而是以应用筛选后的首个视口为起点逐屏向下：每屏先校验仍是“已读”
    筛选，再只处理当前视口中“HR + 时间严格早于 cutoff + 身份唯一完整”的行；删除
    一条后重读当前视口继续（列表位移可能带入新行），本屏没有候选才向下滚一屏。
    顶部只有起始页自带 B3 显式标记（`top_reached=True`）才算证明，否则边界收尾报告
    `top_not_verified`。已处理身份集合保证同次运行不重复派发；旧 bounds、旧行号与
    旧 XML 一律不复用。单屏读取和单条删除都只使用剩余预算。
    每条删除前检查停止哨兵：命中则不再派发下一条，已发生的删除保留不重试。
    """

    # 扫描首次读取仍须证明“已读”筛选生效；否则不得在未筛选列表上删除。
    if not _read_filter_active(current):
        return False, "filter_lost"
    top_proven = current.top_reached is True

    handled: set[tuple[str, ...]] = set()
    gap = False
    screen_index = 0
    emit_screen = True
    while True:
        if not _read_filter_active(current):
            return False, "filter_lost"
        candidates = _collect_screen_candidates(
            current, state, now=now, cutoff=cutoff,
            journal=journal, screen_index=screen_index, emit_screen=emit_screen,
        )
        emit_screen = False
        candidate = next((item for item in candidates if item[0] not in handled), None)
        if candidate is not None:
            key, ref = candidate
            if journal is not None and journal.stop_requested():
                _emit(
                    journal, "guard.stop", status="stopped", reason="stop_requested",
                )
                state.stop_reason = "stop_requested"
                return False, "stop_requested"
            handled.add(key)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False, "budget_exhausted"
            outcome, action, evidence_ref = _reserve_and_delete(
                ctx, actions, ref, key=key, deadline=deadline,
                cleanup_days=cleanup_days, cutoff=cutoff, writer=writer,
                journal=journal, target_hash=_target_hash(key),
            )
            if evidence_ref is not None and state.evidence_ref is None:
                state.evidence_ref = evidence_ref
            if outcome == "performed":
                state.deleted += 1
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False, "budget_exhausted"
                try:
                    current = actions.read_conversation_list(timeout_s=remaining)
                except BossActionError as error:
                    if not _is_budget_timeout(error, deadline):
                        raise
                    return False, "budget_exhausted"
                continue
            if outcome == "not_performed":
                state.not_performed += 1
                state.stop_reason = (
                    action.reason if action is not None else "not_performed"
                )
            elif outcome == "unknown":
                state.unknown += 1
                state.stop_reason = action.reason if action is not None else "unknown"
            else:
                state.audit_failed += 1
                state.stop_reason = "audit_failed"
            return False, state.stop_reason

        if current.bottom_reached is True:
            return _settled_result(top_proven=top_proven, gap=gap)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False, "budget_exhausted"
        try:
            following = actions.scroll_conversations(
                "down", timeout_s=remaining, before=current,
            )
        except BossActionError as error:
            if not _is_budget_timeout(error, deadline):
                raise
            return False, "budget_exhausted"
        if not _read_filter_active(following):
            return False, "filter_lost"
        unchanged = following.changed is False or (
            current.viewport_id is not None
            and following.viewport_id == current.viewport_id
        )
        if unchanged:
            if following.bottom_reached is True:
                return _settled_result(top_proven=top_proven, gap=gap)
            return False, "no_progress"
        if not following.overlap_refs:
            gap = True
        current = following
        screen_index += 1
        emit_screen = True


def _delete_final_status(
    state: _DeleteState, *, scan_complete: bool, scan_reason: str,
) -> tuple[str, str | None]:
    """把逐屏删除的停止事实收敛为对外 `status` 与 `reason`。"""

    if state.audit_failed:
        return "failed", "audit_failed"
    if state.stop_reason is not None:
        return "stopped", state.stop_reason
    if scan_reason == "filter_lost":
        return "failed", "filter_lost"
    if scan_complete:
        return "completed", None
    return ("partial" if state.deleted else "stopped"), scan_reason


def _reserve_and_delete(
    ctx: "RunContext",
    actions: Any,
    ref: ConversationRef,
    *,
    key: tuple[str, ...],
    deadline: float,
    cleanup_days: int,
    cutoff: datetime,
    writer: _EvidenceWriter,
    journal: Any = None,
    target_hash: str | None = None,
) -> tuple[str, DeleteConversationResult | None, str | None]:
    """先落审计预留，再派发一次删除，返回 `(结果, 动作结果, 证据相对引用)`。

    结果取值为 `performed`/`not_performed`/`unknown`/`audit_failed`；预留无执行权
    时按 `not_performed` 处理（本次运行同键已派发或前次未决），不调用删除动作。
    `journal` 存在时按 `reserve`→`delete.start`→`delete.result` 发脱敏事件，只带
    候选身份哈希与动作结果，不含姓名/公司/职位/正文/路径。
    """

    from workflows import records

    subject_key = "|".join(key)
    scan = {
        "cleanup_days": cleanup_days,
        "cutoff": _shanghai_time(cutoff).isoformat(),
        "timezone": str(SHANGHAI),
        "scan_subject": list(key),
        "identity_kind": key[0],
    }
    try:
        lease = records.reserve_message_cleanup(ctx, subject_key=subject_key, scan=scan)
    except Exception:
        _emit(journal, "reserve", action=target_hash, status="failed")
        return "audit_failed", None, None
    if not lease.authority:
        _emit(journal, "reserve", action=target_hash, status="not_authorized")
        return "not_performed", None, None
    _emit(journal, "reserve", action=target_hash, status="reserved")
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        _safe_record(ctx, lease.decision_id, "not_performed", subject_key=subject_key)
        return "not_performed", None, None
    _emit(journal, "delete.start", action=target_hash)
    device_operation_id: str | None = None
    device_trace: dict[str, Any] | None = None
    try:
        action = actions.delete_conversation(ref, timeout_s=remaining)
    except BossActionError as error:
        device_operation_id = error.device_operation_id
        device_trace = trace_unavailable_marker(error)
        action = DeleteConversationResult(
            status="unknown", reason="action_error", target_key=None,
            page_before=None, page_after=None, before=None, menu=None,
            confirmation=None, after=None, confirm_clicks=0,
            effect_may_have_occurred=True,
        )
    evidence_ref = writer.capture(action)
    _emit(
        journal, "delete.result", action=target_hash,
        status=action.status, reason=action.reason,
    )
    if action.status == "deleted":
        outcome = "performed"
    elif action.status == "not_performed":
        outcome = "not_performed"
    else:
        outcome = "unknown"
    if device_trace is None and outcome != "performed":
        device_trace = trace_unavailable_marker(
            getattr(getattr(actions, "device", None), "trace", None)
        )
    evidence = {
        "status": action.status,
        "reason": action.reason,
        "confirm_clicks": action.confirm_clicks,
        "effect_may_have_occurred": action.effect_may_have_occurred,
    }
    if evidence_ref is not None:
        evidence["evidence_ref"] = evidence_ref
    if not _safe_record(
        ctx, lease.decision_id, outcome, subject_key=subject_key, evidence=evidence,
        device_operation_id=device_operation_id, device_trace=device_trace,
    ):
        return "audit_failed", action, evidence_ref
    return outcome, action, evidence_ref


def _safe_record(
    ctx: "RunContext",
    decision_id: int,
    result: str,
    *,
    subject_key: str,
    evidence: dict[str, Any] | None = None,
    device_operation_id: str | None = None,
    device_trace: dict[str, Any] | None = None,
) -> bool:
    """回写清理结果；任何异常都视为审计失败，调用方必须停止后续删除。"""

    from workflows import records

    try:
        records.record_message_cleanup_result(
            ctx, decision_id, result, subject_key=subject_key, evidence=evidence,
            device_operation_id=device_operation_id, device_trace=device_trace,
        )
        return True
    except Exception:
        return False


def _restore_filter(
    actions: Any, state: _DeleteState, *, original_active: bool | None, deadline: float,
) -> None:
    """尽力恢复运行前的筛选状态；失败只标记，不改变已发生的删除事实。

    恢复后以动作层返回的核验页面为准：只有仍明确处于“已读”筛选或筛选状态无法
    读取时才标记 `filter_restore_failed`。列表已无筛选（`filter_active is False`）
    即视为恢复成功，即使运行前状态未知也不再误报。
    """

    remaining = deadline - time.monotonic()
    if remaining <= 0:
        state.filter_restore_failed = True
        return
    try:
        restored = actions.restore_conversation_filter(
            original_active=bool(original_active is True), timeout_s=remaining,
        )
    except BossActionError:
        state.filter_restore_failed = True
        return
    state.scan.page = restored.page or state.scan.page
    if restored.filter_active is None:
        state.filter_restore_failed = True
    elif (
        restored.filter_active is True
        and restored.filter_source == ConversationFilterMode.READ.value
    ):
        state.filter_restore_failed = True


def run_message_cleanup_delete(
    ctx: "RunContext",
    actions: Any,
    *,
    cleanup_days: int,
    operation_id: str,
    timeout_s: float,
    evidence_root: str | Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """按保留天数删除“已读且严格超期”的 HR 会话；先审计再删除，unknown 立即停止。

    流程：单次采样上海时间与 cutoff；记录并应用“已读”筛选并核验；不再上滑到顶，
    直接以应用筛选后的首个视口为起点逐屏向下定位删除（平台上滑会清除“已读”筛选）
    ——每屏先校验仍是“已读”筛选，再对“HR + 时间严格早于 cutoff + 身份唯一完整”
    的行按顺序执行，删除一条后重读当前视口继续，本屏无候选才向下滚一屏（角标未知
    在已读筛选内按已读处理）；顶部只在起始页自带 B3 显式标记时才视为已证明，否则
    边界收尾报告 `top_not_verified`；每条的 `reserve_message_cleanup` 落库成功后才
    调用一次 `delete_conversation`；`deleted` 回写 performed 并继续，`not_performed`
    记录后停止整批，`unknown` 记录现场后停止整批且不重试；审计失败不派发并停止；
    结束后尽力恢复原筛选并核验，只有仍明确处于已读筛选或无法读取时才标记
    `filter_restore_failed`。
    """

    if type(cleanup_days) is not int or cleanup_days <= 0:
        return _delete_failure(operation_id, "cleanup_days_invalid")
    if (
        isinstance(timeout_s, bool)
        or not isinstance(timeout_s, (int, float))
        or not math.isfinite(timeout_s)
        or timeout_s <= 0
    ):
        return _delete_failure(operation_id, "timeout_invalid", cleanup_days=cleanup_days)

    sampled_now = _shanghai_time(now)
    cutoff = cleanup_cutoff(sampled_now, cleanup_days)
    deadline = time.monotonic() + float(timeout_s)
    state = _DeleteState(run_id=_evidence_run_id(operation_id, sampled_now))
    run_dir = None if evidence_root is None else Path(evidence_root) / state.run_id
    writer = _EvidenceWriter(run_dir, state.run_id)
    try:
        journal = monitor.journal_for(operation_id)
        owns_journal = monitor.current_journal() is None
    except Exception:
        journal = None
        owns_journal = False
    device_trace = getattr(getattr(actions, "device", None), "trace", None)
    monitor.note_device_trace(journal, device_trace)
    if owns_journal:
        _emit(journal, "run.start", status="running")

    def _finish(result: dict[str, Any]) -> dict[str, Any]:
        """写入 summary（以及独立运行时的 run.end）后返回删除结果。"""

        monitor.note_device_trace(journal, device_trace)
        _emit(
            journal, "summary", status=result.get("status"), reason=result.get("reason"),
            count=int(result.get("scanned_conversations") or 0),
        )
        if owns_journal:
            _emit(
                journal, "run.end", status=result.get("status"),
                reason=result.get("reason"),
                count=int(result.get("deleted") or 0),
            )
        return result

    # 阶段 1：导航消息列表并读取/记录运行前筛选状态。
    try:
        opened = actions.open_messages(timeout_s=float(timeout_s))
    except BossActionError as error:
        _emit(journal, "open_messages", status="failed", reason=error.reason)
        if not _is_budget_timeout(error, deadline):
            return _finish(
                _delete_failure(operation_id, error.reason, cleanup_days=cleanup_days)
            )
        return _finish(_delete_failure(
            operation_id, "budget_exhausted", cleanup_days=cleanup_days, state=state,
        ))
    _emit(journal, "open_messages", status="ok")
    state.scan.page = opened
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return _finish(_delete_failure(
            operation_id, "budget_exhausted", cleanup_days=cleanup_days, state=state,
        ))
    try:
        before_filter = actions.read_conversation_list(timeout_s=remaining)
    except BossActionError as error:
        if not _is_budget_timeout(error, deadline):
            return _finish(
                _delete_failure(operation_id, error.reason, cleanup_days=cleanup_days)
            )
        return _finish(_delete_failure(
            operation_id, "budget_exhausted", cleanup_days=cleanup_days, state=state,
        ))
    state.scan.page = before_filter.page or state.scan.page
    original_active = before_filter.filter_active

    # 阶段 2：应用“已读”筛选并要求结果页确认已应用；无法确认则不删除。
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return _finish(_delete_failure(
            operation_id, "budget_exhausted", cleanup_days=cleanup_days, state=state,
        ))
    try:
        applied = actions.set_conversation_filter(
            ConversationFilterMode.READ, timeout_s=remaining,
        )
    except BossActionError as error:
        state.filter_applied = False
        state.filter_restore_failed = True
        reason = "budget_exhausted" if _is_budget_timeout(error, deadline) else error.reason
        _emit(journal, "filter_apply", status="failed", reason=reason)
        return _finish(
            _delete_failure(operation_id, reason, cleanup_days=cleanup_days, state=state)
        )
    state.scan.page = applied.page or state.scan.page
    if applied.filter_source != ConversationFilterMode.READ.value or applied.filter_active is not True:
        state.filter_applied = False
        _emit(
            journal, "filter_apply", status="unconfirmed",
            reason="filter_application_unconfirmed",
        )
        _restore_filter(actions, state, original_active=original_active, deadline=deadline)
        _emit(
            journal, "restore_filter",
            status=("failed" if state.filter_restore_failed else "ok"),
        )
        return _finish(_delete_failure(
            operation_id, "filter_application_unconfirmed",
            cleanup_days=cleanup_days, state=state,
        ))
    state.filter_applied = True
    _emit(journal, "filter_apply", status="applied")

    # 阶段 3：在已读列表内逐屏定位删除；删除后重读当前视口，本屏无候选才滚屏。
    scan_complete = False
    scan_reason = "failed"
    try:
        scan_complete, scan_reason = _delete_by_screen(
            ctx, actions, state, writer, applied,
            deadline=deadline, now=sampled_now, cutoff=cutoff, cleanup_days=cleanup_days,
            journal=journal,
        )
    except BossActionError as error:
        _restore_filter(actions, state, original_active=original_active, deadline=deadline)
        _emit(
            journal, "restore_filter",
            status=("failed" if state.filter_restore_failed else "ok"),
        )
        if not _is_budget_timeout(error, deadline):
            return _finish(_delete_failure(
                operation_id, error.reason, cleanup_days=cleanup_days, state=state,
            ))
        scan_reason = "budget_exhausted"
    state.scanned = len(state.scan.outcomes)
    state.eligible = state.scan.counts["eligible"]

    # 阶段 4：尽力恢复运行前筛选状态并核验。
    _restore_filter(actions, state, original_active=original_active, deadline=deadline)
    _emit(
        journal, "restore_filter",
        status=("failed" if state.filter_restore_failed else "ok"),
    )

    status, reason = _delete_final_status(
        state, scan_complete=scan_complete, scan_reason=scan_reason,
    )
    return _finish(_delete_result(
        operation_id=operation_id,
        status=status,
        reason=reason,
        cleanup_days=cleanup_days,
        state=state,
        scan_complete=scan_complete,
        scan_reason=scan_reason,
    ))


__all__ = [
    "ConversationTime",
    "SHANGHAI",
    "classify_cleanup_candidate",
    "cleanup_cutoff",
    "cleanup_identity",
    "is_cleanup_eligible",
    "parse_conversation_time",
    "run_message_cleanup",
    "run_message_cleanup_delete",
]
