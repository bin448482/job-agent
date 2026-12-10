"""实现 BOSS 会话清理的保守判定、只读 dry-run 扫描与有删除副作用的清理批次。

只读纯函数和工作流复用 B3 列表读取/滚动；删除批次清除运行前已有筛选后快速
归位最旧端，再单遍向较新方向逐屏定位删除，并复用 B4 会话删除动作和 `records`
的预留/审计接口，先审计再删除、unknown 立即停止。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, time as datetime_time, timedelta
from pathlib import Path
from typing import Any, TYPE_CHECKING
from zoneinfo import ZoneInfo

from actions.boss import messages
from actions.boss.messages import (
    ConversationKind,
    ConversationRef,
    ConversationSummary,
)
from actions.boss.types import BossActionError, DeleteConversationResult, ListPage, PageKind, PageState
from actions.device.trace import trace_unavailable_marker
from workflows import monitor
from database.queries import InboxQueryError, has_pending_followup_for_ref

if TYPE_CHECKING:
    from workflows.context import RunContext


SHANGHAI = ZoneInfo("Asia/Shanghai")

_BUDGET_TIMEOUT_TOLERANCE_S = 0.05

# 快速归位最旧端时每批连续手势次数（B3 允许上限），批次之间只读一次最终视口。
_SEEK_OLDEST_SWIPES_PER_BATCH = 4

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


_CLEANUP_SUMMARY_KEYS = (
    "scan_complete",
    "dry_run",
    "scanned_conversations",
    "eligible_conversations",
    "deleted",
    "not_performed",
    "unknown",
    "audit_failed",
    "skipped_recent",
    "skipped_timestamp_unknown",
    "skipped_identity_incomplete",
    "skipped_identity_ambiguous",
    "skipped_unsupported_kind",
    "skipped_pending_followup",
)


def _emit_cleanup_summary(journal: Any, result: dict[str, Any]) -> None:
    """从已核实结果字典取白名单计数写入单条 ``message_cleanup`` summary。

    只读取结果里实际存在的键，`emit_summary` 会为缺失键补 0；`scan_complete`
    与 `dry_run` 保持 bool。任何失败都不改变清理结果。
    """

    counts = {key: result[key] for key in _CLEANUP_SUMMARY_KEYS if key in result}
    monitor.emit_summary(
        journal, "message_cleanup",
        status=result.get("status"), reason=result.get("reason"), counts=counts,
    )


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
    """复用动作层的公司+联系人或联系人+预览哈希作为跨视口重叠键。"""

    return messages.conversation_identity(ref)


def cleanup_identity(summary: ConversationSummary) -> tuple[str, ...] | None:
    """清理候选与定位动作共用会话身份，类型仍由候选资格独立判断。"""

    return messages.conversation_identity(summary.ref)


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
        message_id=_normalized_field(ref.message_id),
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
    ignore_unread: bool = False,
) -> str:
    """按固定优先级判断候选状态，任何证据缺口都不会落入 eligible。

    ``ignore_unread`` 默认关闭，dry-run 保持既有 unread-aware 语义；仅正式删除
    路径经 ``_classify_delete_candidate`` 打开它，此时未读标志（True/False/None）
    不再阻止超期 HR 候选，但类型、时间、身份证据缺口仍按原优先级拦截。
    """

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
    if ignore_unread:
        return "eligible"
    if summary.unread is None:
        return "unread_unknown"
    if summary.unread:
        return "pending_unread"
    return "eligible"


def _classify_delete_candidate(
    summary: ConversationSummary,
    *,
    now: datetime,
    cutoff: datetime,
    identity_ambiguous: bool = False,
) -> str:
    """判断正式删除候选：严格超期 HR 不再因 unread 标志被保留。

    用户已明确覆盖此前“未读保留”决定：`unread` 为 True、False 或 None 都不
    阻断时间与身份均可证明的 HR 删除。此函数不改写 summary 的 unread 事实，
    只在删除路径的分类里忽略它；dry-run 仍走默认 unread-aware 分类。
    """

    return classify_cleanup_candidate(
        summary, now=now, cutoff=cutoff,
        identity_ambiguous=identity_ambiguous, ignore_unread=True,
    )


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
    journal: Any = None,
) -> None:
    """把一页会话合并到跨视口状态并按唯一身份保守去重。

    dry-run 按原始 unread 事实分类。`journal` 存在时按页序号发 `scan.screen`、
    按行发脱敏 `candidate`（仅身份哈希与是否超期），事件写入失败不影响统计。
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
        status = classify_cleanup_candidate(
            item,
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
    journal: Any = None,
) -> None:
    """按读取顺序把预算截止前已确认的视口计入统计，身份去重避免重复计数。

    只在向上定位阶段预算耗尽时使用：此时没有后续向下遍历，必须保留已确认
    视口的候选；初始页也可能就是最后可用页，只在此处计一次。
    """

    for page in pages:
        _consume_page(
            state, page, now=now, cutoff=cutoff, journal=journal,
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
                state, confirmed, now=now, cutoff=cutoff, journal=journal,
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
                state, confirmed, now=now, cutoff=cutoff, journal=journal,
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
            state, following, now=now, cutoff=cutoff, journal=journal,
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

    try:
        journal = monitor.journal_for(operation_id)
        owns_journal = monitor.current_journal() is None
    except Exception:
        journal = None
        owns_journal = False
    device_trace = getattr(getattr(actions, "device", None), "trace", None)

    def _finish(result: dict[str, Any]) -> dict[str, Any]:
        """写入 summary（以及独立运行时的 run.end）后返回扫描结果。"""

        monitor.note_device_trace(journal, device_trace)
        _emit_cleanup_summary(journal, result)
        if owns_journal:
            _emit(
                journal, "run.end", status=result.get("status"),
                reason=result.get("reason"),
                count=int(result.get("eligible_conversations") or 0),
            )
        return result

    def _finish_without_run(result: dict[str, Any]) -> dict[str, Any]:
        """设备动作前的参数失败只写 summary，不产生 run.start/run.end。"""

        monitor.note_device_trace(journal, device_trace)
        _emit_cleanup_summary(journal, result)
        return result

    if not dry_run:
        return _finish_without_run({
            "workflow": "message_cleanup",
            "operation_id": operation_id,
            "status": "failed",
            "reason": "deletion_not_calibrated",
            "dry_run": False,
        })
    if type(deletion_days) is not int or deletion_days <= 0:
        return _finish_without_run(_failure(operation_id, "cleanup_days_invalid"))
    if (
        isinstance(timeout_s, bool)
        or not isinstance(timeout_s, (int, float))
        or not math.isfinite(timeout_s)
        or timeout_s <= 0
    ):
        return _finish_without_run(
            _failure(operation_id, "timeout_invalid", cleanup_days=deletion_days)
        )

    sampled_now = _shanghai_time(now)
    cutoff = cleanup_cutoff(sampled_now, deletion_days)
    deadline = time.monotonic() + float(timeout_s)
    state = _ScanState()
    monitor.note_device_trace(journal, device_trace)
    if owns_journal:
        _emit(journal, "run.start", status="running")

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
    skipped_pending_followup: int = 0
    skipped_pending_keys: set[tuple[str, ...]] = field(default_factory=set)
    pending_contacts: frozenset[str] | None = None
    audit_failed: int = 0
    # 删除批次只清除运行前已有筛选、从不应用“已读”筛选，固定为 False。
    filter_applied: bool = False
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
        "skipped_pending_followup": state.skipped_pending_followup,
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


def _filter_state_reason(page: ListPage[ConversationSummary]) -> str | None:
    """返回当前视口不处于明确未筛选状态时的停止原因；未筛选时返回 None。

    删除批次运行前会清除已有筛选，此后只接受 `filter_active is False` 的列表：
    筛选被重新激活（True）或状态无法确认（None）都必须停止，不在状态不明的
    列表上继续删除。
    """

    if page.filter_active is False:
        return None
    if page.filter_active is True:
        return "filter_active"
    return "filter_unknown"


def _is_messages_page(page: ListPage[ConversationSummary]) -> bool:
    """页面已知时要求仍是消息列表；页面未知（合成页无 page）不据此拦截。"""

    return page.page is None or page.page.kind is PageKind.MESSAGES


def _seek_oldest(
    actions: Any,
    state: _DeleteState,
    current: ListPage[ConversationSummary],
    *,
    deadline: float,
    journal: Any = None,
) -> tuple[ListPage[ConversationSummary], bool, str | None]:
    """批量向旧端滚动快速归位 BOSS 当前可加载列表的最旧端。

    每批执行至多 4 次 ``down`` 手势后只读取一个最终视口（B3 ``swipe_count``）；
    实机校准：BOSS 会话列表 ``down`` 手势向较旧内容滚动、``up`` 向较新内容
    滚动（与 dry-run ``_scroll_to_bottom`` 一致）；``tv_foot=以上是30天内的
    联系人`` 是列表最旧端页脚。归位途中的视口不分类、不计数，删除单遍会从最旧端逐屏重新处理。只有某批
    最终视口显式带 `bottom_reached=True` 才证明到达最旧端并返回该视口；若一批
    手势后视口没有变化且无底部证据，返回 `oldest_boundary_unverified`（零删除，
    不把“没滚不动”伪造为到底）。预算耗尽返回 `budget_exhausted`，停止哨兵命中
    返回 `stop_requested`。每批发脱敏 `seek_oldest` 事件（批次号、边缘证明与
    手势次数，只用 monitor 白名单字段），不含文本、姓名或路径。显式底部标记
    至多只证明当前约 30 天历史可见边界，不证明更早历史已扫描。
    """

    filter_reason = _filter_state_reason(current)
    if filter_reason is not None:
        return current, False, filter_reason
    if not _is_messages_page(current):
        return current, False, "oldest_boundary_unverified"
    state.scan.page = current.page or state.scan.page
    batch = 0
    while current.bottom_reached is not True:
        if journal is not None and journal.stop_requested():
            _emit(journal, "guard.stop", status="stopped", reason="stop_requested")
            return current, False, "stop_requested"
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return current, False, "budget_exhausted"
        batch += 1
        try:
            following = actions.scroll_conversations(
                "down", timeout_s=remaining, before=current,
                swipe_count=_SEEK_OLDEST_SWIPES_PER_BATCH,
            )
        except BossActionError as error:
            if not _is_budget_timeout(error, deadline):
                raise
            return current, False, "budget_exhausted"
        state.scan.page = following.page or state.scan.page
        reason = _filter_state_reason(following)
        if reason is not None:
            _emit(
                journal, "seek_oldest", count=batch, status="unverified",
                reason=f"swipes={_SEEK_OLDEST_SWIPES_PER_BATCH}",
            )
            return following, False, reason
        if not _is_messages_page(following):
            _emit(
                journal, "seek_oldest", count=batch, status="unverified",
                reason=f"swipes={_SEEK_OLDEST_SWIPES_PER_BATCH}",
            )
            return following, False, "oldest_boundary_unverified"
        unchanged = following.changed is False or (
            current.viewport_id is not None
            and following.viewport_id == current.viewport_id
        )
        bottom = following.bottom_reached is True
        _emit(
            journal, "seek_oldest", count=batch,
            status=("bottom" if bottom else "continue"),
            reason=f"swipes={_SEEK_OLDEST_SWIPES_PER_BATCH}",
        )
        if unchanged and not bottom:
            return following, False, "oldest_boundary_unverified"
        current = following
    return current, True, None


def _collect_screen_candidates(
    page: ListPage[ConversationSummary],
    state: _DeleteState,
    ctx: "RunContext",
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
    删除资格只走 ``_classify_delete_candidate``：超期 HR 不再因 unread 标志
    被保留，但系统/未知类型、时间未知、身份不完整或歧义仍跳过。`journal`
    存在时按行发脱敏 `candidate`（仅身份哈希与是否超期）；`emit_screen`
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
        status = _classify_delete_candidate(
            item, now=now, cutoff=cutoff, identity_ambiguous=ambiguous,
        )
        pending_reason = None
        if status == "eligible" or (
            status == "identity_incomplete"
            and item.kind is ConversationKind.HR
            and is_cleanup_eligible(parse_conversation_time(item.timestamp_text, now=now), cutoff)
        ):
            pending_reason = _pending_followup_reason(ctx, state, item.ref)
        if pending_reason is not None:
            pending_key = _scan_identity(item)
            if pending_key not in state.skipped_pending_keys:
                state.skipped_pending_keys.add(pending_key)
                state.skipped_pending_followup += 1
        if journal is not None:
            _emit(
                journal,
                "candidate",
                action=_target_hash(_scan_identity(item)),
                status=("expired" if status == "eligible" else "not_eligible"),
                reason=pending_reason or status,
            )
        _record_outcome(state.scan, _scan_identity(item), status)
        if status == "eligible" and identity is not None and pending_reason is None:
            candidates.append((identity, _freeze_identity(item.ref)))
    return candidates


def _legacy_pending_followup_contacts(ctx: "RunContext", state: _DeleteState) -> frozenset[str]:
    """Load normalized contacts with pending followups for legacy conversation keys.

    This temporary read-only fallback protects old `boss:observed:*` records until T7
    unifies contact matching and conversation-key derivation.
    """

    if state.pending_contacts is None:
        rows = ctx.connection.execute(
            """SELECT DISTINCT c.contact_name
               FROM workflow_decisions AS wd
               JOIN operation_records AS op ON op.operation_id = wd.operation_id
               JOIN hr_messages AS m ON m.message_key = wd.subject_key
               JOIN hr_conversations AS c ON c.conversation_key = m.conversation_key
               WHERE op.workflow_id = 'unread_hr' AND wd.workflow_id = 'unread_hr'
                 AND wd.decision_type = 'hr_followup'
                 AND wd.subject_type = 'message' AND wd.action_result = 'pending'"""
        ).fetchall()
        state.pending_contacts = frozenset(
            value for row in rows
            if (value := _normalized_field(row[0])) is not None
        )
    return state.pending_contacts


def _pending_followup_reason(
    ctx: "RunContext", state: _DeleteState, ref: ConversationRef,
) -> str | None:
    """Return the exact or conservative contact-match reason before cleanup deletion."""

    if ref.identity_ambiguous:
        return None
    try:
        match = has_pending_followup_for_ref(ctx.connection, ref)
    except InboxQueryError as error:
        if str(error) != "inbox_ref_identity_incomplete":
            # Unreadable inbox state cannot prove that deletion is clear.
            return "pending_followup_contact" if _normalized_field(ref.contact) else "pending_followup_exact"
        match = {"has_pending": False}
    except sqlite3.Error:
        return "pending_followup_contact" if _normalized_field(ref.contact) else "pending_followup_exact"
    if match.get("has_pending"):
        return "pending_followup_exact"
    contact = _normalized_field(ref.contact)
    if contact:
        try:
            if contact in _legacy_pending_followup_contacts(ctx, state):
                return "pending_followup_contact"
        except sqlite3.Error:
            return "pending_followup_contact"
    return None


def _settled_result(*, top_proven: bool, gap: bool) -> tuple[bool, str]:
    """从最旧端向较新遍历到边界时判断能否声明完整扫描。

    只有新方向边界视口显式带 B3 顶部标记（`top_reached=True`）才算到达最新端；
    没有显式标记时保守返回 `top_not_verified`，不得宣称完整。出现断档时返回
    `viewport_gap`。这里的“完整”仍只覆盖 BOSS 当前可加载范围（约 30 天可见
    历史），不证明更早历史已扫描。
    """

    if gap:
        return False, "viewport_gap"
    if not top_proven:
        return False, "top_not_verified"
    return True, "complete"


def _after_view(
    action: DeleteConversationResult | None,
    current: ListPage[ConversationSummary],
) -> ListPage[ConversationSummary] | None:
    """用删除动作紧随其后读取的 ``after`` 证据重建视口，避免重复整页读取。

    只有 ``after`` 页面仍是消息列表且带有非空 XML 时才重建；筛选来源沿用刚消费的
    ``current``。证据缺失、页面类型不符或 XML 为空时返回 ``None``，由调用方退回
    原有 ``read_conversation_list`` 路径。重建只解析已取得的证据，不访问设备，也
    不声称页面在解析后仍然新鲜。
    """

    after = action.after if action is not None else None
    if after is None or after.page is None:
        return None
    if after.page.kind is not PageKind.MESSAGES:
        return None
    if not isinstance(after.ui_xml, str) or not after.ui_xml.strip():
        return None
    return messages.parse_conversation_list(
        after.page, after.ui_xml, screenshot=(after.screenshot or None),
        filter_source=current.filter_source,
    )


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
    """从已证明最旧端单遍向较新方向逐屏定位并删除，返回 `(scan_complete, scan_reason)`。

    `current` 是 `_seek_oldest` 已证明的最旧端视口（`bottom_reached=True`），直接
    复用以免重复读取。每屏先校验仍是消息列表且处于明确未筛选状态，再按行顺序
    只处理当前视口中“HR + 时间严格早于 cutoff + 身份唯一完整”的行（unread 标志
    不再阻断删除）；删除一条后重读当前视口继续本屏（列表位移可能带入新行），
    本屏没有候选才 ``up`` 滚一屏向较新方向（实机校准：``up`` 向较新、``down``
    向较旧），且要求相邻视口有重叠、无断档。
    直到某屏显式带 B3 顶部标记（`top_reached=True`）才算到达最新端并可声明完整；
    向新方向滚不动但无顶部标记时报告 `top_not_verified`（已删除保留计数）。
    已处理身份集合保证同次运行不重复派发；旧 bounds、旧行号与旧 XML 一律不复用。
    单屏读取和单条删除都只使用剩余预算。每条删除前检查停止哨兵：命中则不再
    派发下一条，已发生的删除保留不重试。
    """

    handled: set[tuple[str, ...]] = set()
    screen_index = 0
    emit_screen = True
    while True:
        filter_reason = _filter_state_reason(current)
        if filter_reason is not None:
            return False, filter_reason
        if not _is_messages_page(current):
            return False, "unsupported_page"
        state.scan.page = current.page or state.scan.page
        candidates = _collect_screen_candidates(
            current, state, ctx, now=now, cutoff=cutoff,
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
                journal=journal, target_hash=_target_hash(key), before=current,
            )
            if evidence_ref is not None and state.evidence_ref is None:
                state.evidence_ref = evidence_ref
            if outcome == "performed":
                state.deleted += 1
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False, "budget_exhausted"
                current = _after_view(action, current)
                if current is not None:
                    continue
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

        if current.top_reached is True:
            # 本屏已处理且无候选、又显式到达最新端：单遍遍历完整（范围仍限于
            # BOSS 当前约 30 天可见历史）。
            return _settled_result(top_proven=True, gap=False)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False, "budget_exhausted"
        try:
            following = actions.scroll_conversations(
                "up", timeout_s=remaining, before=current,
            )
        except BossActionError as error:
            if not _is_budget_timeout(error, deadline):
                raise
            return False, "budget_exhausted"
        filter_reason = _filter_state_reason(following)
        if filter_reason is not None:
            return False, filter_reason
        if not _is_messages_page(following):
            return False, "unsupported_page"
        unchanged = following.changed is False or (
            current.viewport_id is not None
            and following.viewport_id == current.viewport_id
        )
        if unchanged:
            if following.top_reached is True:
                return _settled_result(top_proven=True, gap=False)
            # 向较新方向已滚不动但没有显式最新端标记：只能报告顶部未证，
            # 已删除的计数保留在 state 中，结果为 partial/stopped。
            return False, "top_not_verified"
        if not following.overlap_refs:
            # 相邻视口没有可核对重叠即存在断档：停止，不跳屏继续删除。
            return False, "viewport_gap"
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
    if scan_reason in {"filter_unknown", "filter_active", "unsupported_page"}:
        return "failed", scan_reason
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
    before: ListPage[ConversationSummary] | None = None,
) -> tuple[str, DeleteConversationResult | None, str | None]:
    """先落审计预留，再派发一次删除，返回 `(结果, 动作结果, 证据相对引用)`。

    结果取值为 `performed`/`not_performed`/`unknown`/`audit_failed`；预留无执行权
    时按 `not_performed` 处理（本次运行同键已派发或前次未决），不调用删除动作。
    `before` 为刚选出目标的当前视口，透传给删除动作以跳过阶段 1 的重复整页读取；
    动作仍自行做前台守卫并在证据不可用时回退完整读取。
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
        action = actions.delete_conversation(ref, timeout_s=remaining, before=before)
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


def _sync_delete_counts(state: _DeleteState) -> None:
    """把扫描状态同步为对外计数；删除阶段任何出口都必须先同步再构造结果。"""

    state.scanned = len(state.scan.outcomes)
    state.eligible = state.scan.counts["eligible"]


def _clear_existing_filter(
    actions: Any,
    state: _DeleteState,
    current: ListPage[ConversationSummary],
    *,
    deadline: float,
    journal: Any = None,
) -> tuple[ListPage[ConversationSummary] | None, str | None]:
    """清除运行前已激活的筛选并核验为未筛选；成功返回最新视口。

    `filter_active=False` 时不点击任何过滤控件；`True` 时用 B3 既有
    `restore_conversation_filter(original_active=False)` 单击唯一“取消筛选”
    并要求结果页 `filter_active is False`；`None`（状态未知/歧义）直接停止。
    失败返回原因且不删除。批次结束后保持未筛选，不再恢复运行前筛选。
    """

    original_active = current.filter_active
    if original_active is None:
        _emit(journal, "filter_apply", status="failed", reason="filter_unknown")
        return None, "filter_unknown"
    if original_active is False:
        _emit(
            journal, "filter_apply", status="not_required",
            reason="clear_existing_only",
        )
        return current, None
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        state.filter_restore_failed = True
        _emit(journal, "filter_apply", status="failed", reason="budget_exhausted")
        return None, "budget_exhausted"
    try:
        cleared = actions.restore_conversation_filter(
            original_active=False, timeout_s=remaining,
        )
    except BossActionError as error:
        reason = (
            "budget_exhausted" if _is_budget_timeout(error, deadline)
            else error.reason
        )
        state.filter_restore_failed = True
        _emit(journal, "filter_apply", status="failed", reason=reason)
        return None, reason
    state.scan.page = cleared.page or state.scan.page
    if cleared.filter_active is not False:
        state.filter_restore_failed = True
        _emit(
            journal, "filter_apply", status="failed",
            reason="filter_clear_failed",
        )
        return None, "filter_clear_failed"
    _emit(
        journal, "filter_apply", status="not_required",
        reason="clear_existing_only",
    )
    return cleared, None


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
    """按保留天数删除严格超期的 HR 会话；先审计再删除，unknown 立即停止。

    流程：单次采样上海时间与 cutoff；读取运行前筛选状态——已激活时单击一次
    “取消筛选”并核验恢复未筛选，未激活时不点击任何过滤控件，状态未知时停止；
    此后不应用任何读/未读筛选（`filter_applied` 固定 False）。随后批量向上
    快速归位当前可加载列表的最旧端（显式底部标记才算证明，未证明零删除），再
    从最旧端单遍向较新方向逐屏删除：每屏按行顺序对“HR + 时间严格早于 cutoff
    + 身份唯一完整”的行执行（unread 标志不再阻断删除），删除一条后重读当前
    视口继续，本屏无候选才滚一屏且要求相邻视口重叠；显式顶部标记才算完整，
    否则报告 `top_not_verified`。到达底部只证明约 30 天可见边界。每条的
    `reserve_message_cleanup` 落库成功后才调用一次 `delete_conversation`；
    `deleted` 回写 performed 并继续，`not_performed` 记录后停止整批，
    `unknown` 记录现场后停止整批且不重试；审计失败不派发并停止。批次结束
    保持未筛选状态，不恢复运行前被清除的筛选。
    """

    try:
        journal = monitor.journal_for(operation_id)
        owns_journal = monitor.current_journal() is None
    except Exception:
        journal = None
        owns_journal = False
    device_trace = getattr(getattr(actions, "device", None), "trace", None)

    def _finish(result: dict[str, Any]) -> dict[str, Any]:
        """写入 summary（以及独立运行时的 run.end）后返回删除结果。"""

        monitor.note_device_trace(journal, device_trace)
        _emit_cleanup_summary(journal, result)
        if owns_journal:
            _emit(
                journal, "run.end", status=result.get("status"),
                reason=result.get("reason"),
                count=int(result.get("deleted") or 0),
            )
        return result

    def _finish_without_run(result: dict[str, Any]) -> dict[str, Any]:
        """设备动作前的参数失败只写 summary，不产生 run.start/run.end。"""

        monitor.note_device_trace(journal, device_trace)
        _emit_cleanup_summary(journal, result)
        return result

    if type(cleanup_days) is not int or cleanup_days <= 0:
        return _finish_without_run(_delete_failure(operation_id, "cleanup_days_invalid"))
    if (
        isinstance(timeout_s, bool)
        or not isinstance(timeout_s, (int, float))
        or not math.isfinite(timeout_s)
        or timeout_s <= 0
    ):
        return _finish_without_run(
            _delete_failure(operation_id, "timeout_invalid", cleanup_days=cleanup_days)
        )

    sampled_now = _shanghai_time(now)
    cutoff = cleanup_cutoff(sampled_now, cleanup_days)
    deadline = time.monotonic() + float(timeout_s)
    state = _DeleteState(run_id=_evidence_run_id(operation_id, sampled_now))
    run_dir = None if evidence_root is None else Path(evidence_root) / state.run_id
    writer = _EvidenceWriter(run_dir, state.run_id)
    monitor.note_device_trace(journal, device_trace)
    if owns_journal:
        _emit(journal, "run.start", status="running")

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

    # 阶段 2：清除运行前已有筛选并核验未筛选；不应用任何读/未读筛选。
    # 状态未知或取消失败时零预留、零删除；`filter_applied` 固定 False。
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return _finish(_delete_failure(
            operation_id, "budget_exhausted", cleanup_days=cleanup_days, state=state,
        ))
    current, clear_reason = _clear_existing_filter(
        actions, state, before_filter, deadline=deadline, journal=journal,
    )
    if clear_reason is not None or current is None:
        return _finish(_delete_failure(
            operation_id, clear_reason or "filter_clear_failed",
            cleanup_days=cleanup_days, state=state,
        ))

    # 阶段 3：批量向上快速归位最旧端；未显式证明底部时零删除。
    scan_complete = False
    scan_reason = "failed"
    try:
        current, oldest_proven, seek_reason = _seek_oldest(
            actions, state, current, deadline=deadline, journal=journal,
        )
    except BossActionError as error:
        _sync_delete_counts(state)
        if not _is_budget_timeout(error, deadline):
            return _finish(_delete_failure(
                operation_id, error.reason, cleanup_days=cleanup_days, state=state,
            ))
        oldest_proven, seek_reason = False, "budget_exhausted"
    if seek_reason == "stop_requested":
        state.stop_reason = "stop_requested"
    if not oldest_proven:
        scan_reason = seek_reason or "oldest_boundary_unverified"
    else:
        # 阶段 4：从已证明最旧端单遍向较新方向逐屏定位删除。
        try:
            scan_complete, scan_reason = _delete_by_screen(
                ctx, actions, state, writer, current,
                deadline=deadline, now=sampled_now, cutoff=cutoff,
                cleanup_days=cleanup_days, journal=journal,
            )
        except BossActionError as error:
            _sync_delete_counts(state)
            if not _is_budget_timeout(error, deadline):
                return _finish(_delete_failure(
                    operation_id, error.reason, cleanup_days=cleanup_days, state=state,
                ))
            scan_reason = "budget_exhausted"
    _sync_delete_counts(state)

    # 批次结束保持未筛选状态：不恢复运行前被清除的筛选，不再调用恢复动作。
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
