"""提供消息清理的保守时间解析、身份归一、候选分类与结果构造纯函数。"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, time as datetime_time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from actions.boss import messages
from actions.boss.messages import (
    ConversationKind,
    ConversationRef,
    ConversationSummary,
)
from actions.boss.types import (
    BossActionError,
    DeleteConversationResult,
    ListPage,
    PageKind,
    PageState,
)


SHANGHAI = ZoneInfo("Asia/Shanghai")

_BUDGET_TIMEOUT_TOLERANCE_S = 0.05

# 快速归位最旧端时每批连续手势次数（B3 允许上限），批次之间只读一次最终视口。
_SEEK_OLDEST_SWIPES_PER_BATCH = 4
# 跨屏连续性遍历的小步手势跨度（占屏幕高度比例）；相较默认整屏跨度保留
# 相邻视口重叠，避免正常滚动被误判为 viewport_gap，实际滚动量需实机校准。
_CONTINUITY_SWIPE_FRACTION = 0.25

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
    """复用动作层的公司+联系人、联系人+职位或联系人+预览哈希作为跨视口重叠键。"""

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
) -> None:
    """把一页会话合并到跨视口状态并按唯一身份保守去重。

    dry-run 按原始 unread 事实分类。
    """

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
        _consume_page(
            state, page, now=now, cutoff=cutoff,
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
    audit_failed: int = 0
    # 删除批次只清除运行前已有筛选、从不应用“已读”筛选，固定为 False。
    filter_applied: bool = False
    filter_restore_failed: bool = False
    evidence_ref: str | None = None
    run_id: str = ""
    stop_reason: str | None = None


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
