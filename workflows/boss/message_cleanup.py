"""实现 BOSS 会话清理的保守时间、身份判断和只读 dry-run 扫描。"""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, time as datetime_time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from actions.boss.messages import ConversationKind, ConversationRef, ConversationSummary
from actions.boss.types import BossActionError, ListPage, PageState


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
) -> None:
    """把一页会话合并到跨视口状态并按唯一身份保守去重。"""

    _observe_filter(state, page)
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
        status = classify_cleanup_candidate(
            item,
            now=now,
            cutoff=cutoff,
            identity_ambiguous=ambiguous,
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
) -> None:
    """按读取顺序把预算截止前已确认的视口计入统计，身份去重避免重复计数。

    只在向上定位阶段预算耗尽时使用：此时没有后续向下遍历，必须保留已确认
    视口的候选；初始页也可能就是最后可用页，只在此处计一次。
    """

    for page in pages:
        _consume_page(state, page, now=now, cutoff=cutoff)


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
            _consume_confirmed(state, confirmed, now=now, cutoff=cutoff)
            return current, False, True
        try:
            following = actions.scroll_conversations("up", timeout_s=remaining)
        except BossActionError as error:
            if not _is_budget_timeout(error, deadline):
                raise
            _consume_confirmed(state, confirmed, now=now, cutoff=cutoff)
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
            following = actions.scroll_conversations("down", timeout_s=remaining)
        except BossActionError as error:
            if not _is_budget_timeout(error, deadline):
                raise
            return current, False, gap, False, True
        _consume_page(state, following, now=now, cutoff=cutoff)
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
        if not _is_budget_timeout(error, deadline):
            raise
        return _budget_result()
    state.page = opened
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return _budget_result()

    try:
        current = actions.read_conversation_list(timeout_s=remaining)
    except BossActionError as error:
        if not _is_budget_timeout(error, deadline):
            raise
        return _budget_result()

    current, top_proven, budget_exhausted = _scroll_to_top(
        actions, state, current, deadline=deadline, now=sampled_now, cutoff=cutoff,
    )
    if not budget_exhausted:
        _consume_page(state, current, now=sampled_now, cutoff=cutoff)
    gap = False
    no_progress = False
    if not budget_exhausted:
        current, bottom_proven, gap, no_progress, budget_exhausted = _scroll_to_bottom(
            actions, state, current, deadline=deadline, now=sampled_now, cutoff=cutoff,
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
    return _result(
        operation_id=operation_id,
        cleanup_days=deletion_days,
        scan_complete=scan_complete,
        scan_reason=scan_reason,
        state=state,
    )


__all__ = [
    "ConversationTime",
    "SHANGHAI",
    "classify_cleanup_candidate",
    "cleanup_cutoff",
    "cleanup_identity",
    "is_cleanup_eligible",
    "parse_conversation_time",
    "run_message_cleanup",
]
