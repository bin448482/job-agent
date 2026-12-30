"""只读核对 Inbox 待办对应的 BOSS 会话、消息新鲜度与未记录出站。"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
import re
import time
from typing import Any, Literal, cast

from actions.boss import BossActions
from actions.boss.messages import (
    ConversationRef, ConversationSummary, ConversationView, Message, MessageDirection,
    MessageType, _is_system_metadata_text, chat_input_draft_sha256,
    matches_conversation_ref,
)
from actions.boss.types import BossActionError, ConversationLocation, ListPage, PageKind
from workflows.boss.unread_capture import (
    _analyze_snapshot, _business_signature, _message_key, _message_namespace,
    _stable_message_key, _target_message_key, outbound_message_key_for_view,
)


@dataclass(frozen=True)
class KnownOutboundMessage:
    """描述会话内已记录的一条出站，供核对区分库内发送与未记录人工出站。"""

    message_key: str
    message_type: str
    content: str
    classification: str | None = None

    def __post_init__(self) -> None:
        """拒绝不完整的库内出站描述，避免把空键当作已知出站。"""

        if (not isinstance(self.message_key, str) or not self.message_key.strip()
                or not isinstance(self.message_type, str) or not self.message_type
                or not isinstance(self.content, str)
                or (self.classification is not None and not isinstance(self.classification, str))):
            raise ValueError("inbox_verify_outbound_message_invalid")


@dataclass(frozen=True)
class KnownTopAction:
    """描述同会话一条已审计的顶部入口图动作，供识别本流程内部出站产物。"""

    action_type: str
    state: str
    operation_id: str | None = None
    action_at: str | None = None

    def __post_init__(self) -> None:
        """拒绝缺少动作类型或状态的记录，避免空记录放行未归属出站。"""

        if (not isinstance(self.action_type, str) or not self.action_type.strip()
                or not isinstance(self.state, str) or not self.state.strip()
                or (self.operation_id is not None and not isinstance(self.operation_id, str))
                or (self.action_at is not None and not isinstance(self.action_at, str))):
            raise ValueError("inbox_verify_top_action_invalid")


@dataclass(frozen=True)
class TopActionContext:
    """保存调用方只读取得的顶部动作事实，不在设备核对中查询数据库。"""

    actions: tuple[KnownTopAction, ...] = ()
    reply_outbound_keys: frozenset[str] = frozenset()
    latest_inbound_at: str | None = None

    def __post_init__(self) -> None:
        """校验顶部动作事实集合、回复键与最近入站时间类型。"""

        if (not isinstance(self.actions, tuple)
                or any(not isinstance(action, KnownTopAction) for action in self.actions)
                or not isinstance(self.reply_outbound_keys, frozenset)
                or any(not isinstance(key, str) or not key for key in self.reply_outbound_keys)
                or (self.latest_inbound_at is not None
                    and not isinstance(self.latest_inbound_at, str))):
            raise ValueError("inbox_verify_top_action_context_invalid")


@dataclass(frozen=True)
class InboxVerifyInput:
    """保存调用方选定的待办与会话身份快照，不在设备核对中查询数据库。

    ``followup_id`` 为 0 表示会话级手动回复当前没有 pending 待办绑定。
    """

    item_id: str
    conversation_key: str
    message_key: str
    followup_id: int
    contact_name: str
    company: str | None
    preview_hash: str | None
    serial: str
    operation_id: str
    job: str | None = None

    def __post_init__(self) -> None:
        """拒绝不完整的会话、待办或设备标识。"""

        if any(not isinstance(value, str) or not value.strip() for value in (
            self.item_id, self.conversation_key, self.message_key,
            self.contact_name, self.serial, self.operation_id,
        )):
            raise ValueError("inbox_verify_input_invalid")
        if type(self.followup_id) is not int or self.followup_id < 0:
            raise ValueError("inbox_verify_followup_id_invalid")
        if self.company is not None and not isinstance(self.company, str):
            raise ValueError("inbox_verify_company_invalid")
        if self.preview_hash is not None and not isinstance(self.preview_hash, str):
            raise ValueError("inbox_verify_preview_hash_invalid")
        if self.job is not None and not isinstance(self.job, str):
            raise ValueError("inbox_verify_job_invalid")


FilterRestoreState = Literal[
    "restored", "failed", "not_needed", "not_restored_original_mode_unknown",
]
_FILTER_MODES = frozenset({"all", "unread", "read"})


@dataclass(frozen=True)
class InboxVerifyResult:
    """返回核对状态及可供记录层使用的设备证据引用。"""

    status: Literal["verified", "missing", "ambiguous", "unverified", "superseded", "blocked"]
    reason_code: str | None
    conversation_key: str
    target_message_key: str
    latest_inbound_message_key: str | None
    unmatched_outbound_message_keys: list[str]
    unmatched_outbound_texts: list[str]
    read_scope: str | None
    scan_complete: bool
    budget_exhausted: bool
    filter_restore: FilterRestoreState
    evidence_ref: str | None
    input_draft_sha256: str | None = None
    # 仅供同进程 Inbox reply 延迟恢复：不把内部筛选模式写入业务库或日志。
    filter_cleared: bool = False
    original_filter_mode: str | None = None
    # unknown_send 核对证据：目标入站在当前已验证视口中可见时，列出其后尚未
    # 归属的文本出站；目标不可见或无平台 ID 的未记录出站不得猜测已发/未发。
    target_inbound_visible: bool = False
    outbound_after_target_message_keys: list[str] = field(default_factory=list)
    outbound_after_target_texts: list[str] = field(default_factory=list)
    # 保留原始正文（不去首尾空白）供回复哈希精确匹配；展示仍用 texts。
    outbound_after_target_contents: list[str] = field(default_factory=list)
    outbound_after_target_identity_unavailable: bool = False


# 真机 XML 从不携带 at_bottom 类尾部标记，故尾部可见须用下滚签名不变的行为证据补足。
_TAIL_PROOF_SCROLL_LIMIT = 6
# 已发送历史核对从最新尾部向上查找目标入站的有界滚动次数上限。
_HISTORY_SCAN_SCROLL_LIMIT = 60
# 历史扫描使用有界小跨度慢速拖动，降低滚动惯性跳屏并保留相邻完整视口重叠。
_HISTORY_SCAN_SWIPE_FRACTION = 0.1
_HISTORY_SCAN_SWIPE_DURATION_MS = 900
# 同一会话内顶部动作步骤到出站产物类别的映射：微信/电话入口与确认共享一个请求产物。
_TOP_ACTION_KINDS = {
    "unread_resume": "resume",
    "unread_wechat_entry": "wechat",
    "unread_wechat_confirm": "wechat",
    "unread_phone_entry": "phone",
    "unread_phone_confirm": "phone",
}
_CLOCK_RE = re.compile(r"(?<!\d)(\d{1,2}):(\d{2})(?!\d)")


def _remaining(deadline: float) -> float:
    """返回动作共享预算的剩余秒数，耗尽时给动作层零预算边界。"""

    return max(0.0, deadline - time.monotonic())


def _prove_latest_tail(
    actions: BossActions,
    view: ConversationView,
    *,
    deadline: float,
    ref: ConversationRef,
) -> tuple[ConversationView, bool]:
    """以有界下滚后业务签名不变证明位于最新尾部；标记本身缺失时返回未证明。

    BOSS 聊天打开时通常已停在底部，首次下滚视图不变即证明；若在历史中段
    打开则继续下滚（最多 6 次，与历史补读上限一致），签名变化说明已移动，
    以沉降后的视图重新判定。设备错误或预算耗尽均不证明，不中断原结果归类。
    """

    if view.latest_tail_visible is True:
        return view, True
    current = view
    for _ in range(_TAIL_PROOF_SCROLL_LIMIT):
        if _remaining(deadline) <= 0:
            break
        try:
            nxt = actions.scroll_conversation(
                "down", timeout_s=_remaining(deadline), expected_ref=ref,
            )
        except BossActionError:
            break
        if nxt.latest_tail_visible is True:
            return nxt, True
        if _business_signature(nxt.messages) == _business_signature(current.messages):
            return nxt, True
        current = nxt
    return current, False


def _same_contact(summary: ConversationSummary, contact_name: str) -> bool:
    """比较联系人展示名，忽略首尾及重复空白。"""

    def normalize(value: str | None) -> str:
        """统一联系人名称中的空白与大小写。"""

        return " ".join((value or "").split()).casefold()

    return normalize(summary.ref.contact) == normalize(contact_name)


def _row_key(
    summary: ConversationSummary, viewport_id: str | None, row_index: int,
) -> tuple[object, ...]:
    """为 contact-only 全列表扫描按列表预览身份去重，不将展示归并写成身份。"""

    if summary.ref.message_id is None:
        return summary.ref.contact, None, viewport_id, row_index
    return summary.ref.contact, summary.ref.message_id


def _full_list_scan(
    actions: BossActions,
    matches: Callable[[ConversationSummary], bool],
    *,
    deadline: float,
) -> tuple[str, ConversationSummary | None, int, bool, bool]:
    """完整扫描候选行；只有到达两端且仅一条身份行时才返回 found。"""

    first = actions.read_conversation_list(timeout_s=_remaining(deadline))
    if first.page is None or first.page.kind != PageKind.MESSAGES:
        return "unsupported_page", None, 0, False, False
    if first.filter_active is not False:
        return "filter_unknown" if first.filter_active is None else "filter_active", None, 0, False, False
    candidates: dict[tuple[object, ...], ConversationSummary] = {}
    seen_viewports: set[str] = set()
    scans = 0

    def collect(page: ListPage[ConversationSummary]) -> None:
        """记录当前视口联系人候选，并按预览身份折叠跨屏重叠。"""

        for index, row in enumerate(page.items):
            if matches(row):
                candidates[_row_key(row, page.viewport_id, index)] = row

    collect(first)
    current = first
    top_complete = first.top_reached is True
    for direction, boundary_name in (("up", "top_reached"), ("down", "bottom_reached")):
        if direction == "down":
            current = first
        seen_viewports.clear()
        while getattr(current, boundary_name) is not True:
            viewport_id = current.viewport_id
            if viewport_id is not None and viewport_id in seen_viewports:
                break
            if viewport_id is not None:
                seen_viewports.add(viewport_id)
            if _remaining(deadline) <= 0:
                return "not_found", None, scans, False, True
            current = actions.scroll_conversations(
                direction, timeout_s=_remaining(deadline), before=current,
            )
            scans += 1
            collect(current)
            if current.page is None or current.page.kind != PageKind.MESSAGES:
                return "unsupported_page", None, scans, False, False
            if current.filter_active is not False:
                return "filter_unknown" if current.filter_active is None else "filter_active", None, scans, False, False
            if current.changed is False:
                break
        if direction == "up":
            top_complete = current.top_reached is True
    complete = top_complete and current.bottom_reached is True
    if not complete:
        return "not_found", None, scans, False, _remaining(deadline) <= 0
    if len(candidates) > 1:
        return "ambiguous", None, scans, True, False
    if not candidates:
        return "not_found", None, scans, True, False
    return "found", next(iter(candidates.values())), scans, True, False


def _contact_only_scan(
    actions: BossActions,
    contact_name: str,
    *,
    deadline: float,
) -> tuple[str, ConversationSummary | None, int, bool, bool]:
    """联系人全列表唯一兜底，不把联系人分组当成持久身份。"""

    return _full_list_scan(
        actions, lambda row: _same_contact(row, contact_name), deadline=deadline,
    )


def _result(
    request: InboxVerifyInput,
    status: str,
    reason: str | None,
    *,
    latest: str | None = None,
    outbound: list[str] | None = None,
    outbound_texts: list[str] | None = None,
    scope: str | None = None,
    complete: bool = False,
    exhausted: bool = False,
    restore: str = "not_needed",
    evidence: str | None = None,
    draft_sha256: str | None = None,
    filter_cleared: bool = False,
    original_filter_mode: str | None = None,
    target_inbound_visible: bool = False,
    outbound_after: list[str] | None = None,
    outbound_after_texts: list[str] | None = None,
    outbound_after_contents: list[str] | None = None,
    outbound_after_identity_unavailable: bool = False,
) -> InboxVerifyResult:
    """按 T0 合同组装结果，避免将设备动作结果改写为业务记录状态。"""

    return InboxVerifyResult(
        status=status, reason_code=reason, conversation_key=request.conversation_key,
        target_message_key=request.message_key, latest_inbound_message_key=latest,
        unmatched_outbound_message_keys=list(outbound or ()),
        unmatched_outbound_texts=list(outbound_texts or ()), read_scope=scope,
        scan_complete=complete, budget_exhausted=exhausted,
        filter_restore=cast(FilterRestoreState, restore),
        evidence_ref=evidence, input_draft_sha256=draft_sha256,
        filter_cleared=filter_cleared, original_filter_mode=original_filter_mode,
        target_inbound_visible=target_inbound_visible,
        outbound_after_target_message_keys=list(outbound_after or ()),
        outbound_after_target_texts=list(outbound_after_texts or ()),
        outbound_after_target_contents=list(
            (outbound_after_texts or ()) if outbound_after_contents is None else outbound_after_contents
        ),
        outbound_after_target_identity_unavailable=outbound_after_identity_unavailable,
    )


def _original_filter_mode(listing: Any) -> str | None:
    """仅当列表明确报告 unread/read/all 时记录原筛选模式，未知不猜测。"""

    mode = getattr(listing, "filter_mode", None)
    return mode if isinstance(mode, str) and mode in _FILTER_MODES else None


def _restore_filter_mode(actions: BossActions, mode: str, *, deadline: float) -> bool:
    """按明确记录的原模式显式恢复筛选，并要求新列表确认已激活。"""

    try:
        restored = actions.set_conversation_filter(mode, timeout_s=_remaining(deadline))
    except BossActionError:
        return False
    return getattr(restored, "filter_active", None) is True


def _recover_filter_after_clear_failure(
    actions: BossActions, mode: str | None, *, deadline: float,
) -> str:
    """清除筛选失败后确认原筛选仍在；原模式已知且已失活时尝试显式恢复。"""

    try:
        preserved = actions.restore_conversation_filter(
            original_active=True, timeout_s=_remaining(deadline),
        )
    except BossActionError as error:
        if error.reason != "filter_original_state_changed":
            return "failed"
    else:
        if getattr(preserved, "filter_active", None) is True:
            return "restored"
    if mode is None:
        return "not_restored_original_mode_unknown"
    return "restored" if _restore_filter_mode(actions, mode, deadline=deadline) else "failed"


def _attach_filter_state(
    result: InboxVerifyResult, *, restore: str, cleared: bool = False,
    mode: str | None = None,
) -> InboxVerifyResult:
    """把筛选恢复状态（及可选的延迟恢复标记）附加到核对结果。"""

    return replace(
        result, filter_restore=cast(FilterRestoreState, restore),
        filter_cleared=cleared, original_filter_mode=mode,
    )


def known_outbound_from_rows(
    rows: Iterable[Mapping[str, object]],
) -> tuple[frozenset[str], tuple[KnownOutboundMessage, ...]]:
    """把会话完整出站记录规整为核对所用的键集合与消息列表。"""

    messages = tuple(
        KnownOutboundMessage(
            message_key=row.get("message_key"),  # type: ignore[arg-type]
            message_type=row.get("message_type"),  # type: ignore[arg-type]
            content=row.get("content"),  # type: ignore[arg-type]
            classification=(
                row.get("classification")  # type: ignore[arg-type]
                if isinstance(row.get("classification"), str) else None
            ),
        )
        for row in rows
    )
    return frozenset(record.message_key for record in messages), messages


def top_action_context_from_record(record: Mapping[str, object]) -> TopActionContext:
    """把只读查询结果规整为顶部动作核对上下文，拒绝缺失或畸形字段。"""

    if not isinstance(record, Mapping):
        raise ValueError("inbox_verify_top_action_context_invalid")
    raw_actions = record.get("actions", ())
    raw_keys = record.get("reply_outbound_keys", ())
    latest = record.get("latest_inbound_at")
    if not isinstance(raw_actions, (list, tuple)) or not isinstance(raw_keys, (list, tuple, set, frozenset)):
        raise ValueError("inbox_verify_top_action_context_invalid")
    actions = []
    for item in raw_actions:
        if not isinstance(item, Mapping):
            raise ValueError("inbox_verify_top_action_context_invalid")
        actions.append(KnownTopAction(
            action_type=item.get("action_type"),  # type: ignore[arg-type]
            state=item.get("state"),  # type: ignore[arg-type]
            operation_id=(
                item.get("operation_id") if isinstance(item.get("operation_id"), str) else None
            ),
            action_at=item.get("action_at") if isinstance(item.get("action_at"), str) else None,
        ))
    if any(not isinstance(key, str) or not key for key in raw_keys) or (
        latest is not None and not isinstance(latest, str)
    ):
        raise ValueError("inbox_verify_top_action_context_invalid")
    return TopActionContext(
        actions=tuple(actions),
        reply_outbound_keys=frozenset(cast(Iterable[str], raw_keys)),
        latest_inbound_at=latest,
    )


def _clock_minute(value: str | None) -> str | None:
    """提取 HH:MM 时钟分钟；ISO 时间取本地钟点，无时钟文本返回 None。"""

    if not isinstance(value, str) or not value.strip():
        return None
    match = _CLOCK_RE.search(value)
    if match is not None:
        hour, minute = int(match.group(1)), int(match.group(2))
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return f"{hour:02d}:{minute:02d}"
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return f"{parsed.hour:02d}:{parsed.minute:02d}"


def _outbound_view_matches(
    messages: list[Message],
    *,
    ref: ConversationRef,
    conversation_key: str,
    known_outbound_keys: frozenset[str],
    known_outbound_messages: tuple[KnownOutboundMessage, ...],
) -> dict[int, tuple[str | None, bool, str | None]]:
    """按视口顺序派生每条出站键并标记库内记录及命中的库内消息键。

    已记录键直接命中；自动回复可能以不透明键入库（如 ``boss:unread:outbound:``），
    因此剩余未按键入案的已核验出站按出现顺序与视口中同类型同文出站对齐，
    只把确实没有库内记录的人工出站留给 answered_external 保护。每项返回
    ``(视口派生键, 是否已知, 对齐到的库内消息键)``。
    """

    known_keys = set(known_outbound_keys)
    verified_remaining: dict[tuple[str, str], list[str]] = {}
    verified_by_key: dict[str, tuple[str, str]] = {}
    for record in known_outbound_messages:
        known_keys.add(record.message_key)
        if record.classification == "new_outbound_verified" and record.content:
            signature = (record.message_type, record.content)
            verified_remaining.setdefault(signature, []).append(record.message_key)
            verified_by_key.setdefault(record.message_key, signature)
    status: dict[int, tuple[str | None, bool, str | None]] = {}
    unrecorded_indexes: list[int] = []
    for index, message in enumerate(messages):
        if message.direction != MessageDirection.OUTBOUND:
            continue
        key = outbound_message_key_for_view(ref, conversation_key, messages, index)
        recorded = key is not None and key in known_keys
        matched_key: str | None = None
        if recorded and key is not None:
            if key in known_outbound_keys:
                matched_key = key
            if key in verified_by_key:
                signature = verified_by_key[key]
                remaining = verified_remaining.get(signature, [])
                if key in remaining:
                    remaining.remove(key)
                    if matched_key is None:
                        matched_key = key
                elif remaining:
                    matched_key = remaining.pop(0)
        status[index] = (key, recorded, matched_key)
        if not recorded:
            unrecorded_indexes.append(index)
    for index in unrecorded_indexes:
        message = messages[index]
        if not isinstance(message.content, str) or not message.content:
            continue
        signature = (message.type.value, message.content)
        remaining = verified_remaining.get(signature, [])
        if remaining:
            matched_key = remaining.pop(0)
            key, _recorded, _matched = status[index]
            status[index] = (key, True, matched_key)
    return status


def _top_action_artifact_indexes(
    messages: list[Message],
    *,
    ref: ConversationRef,
    conversation_key: str,
    inbound_index: int,
    matches: dict[int, tuple[str | None, bool, str | None]],
    pending_outgoing_text: str | None,
    top_action_context: TopActionContext,
) -> set[int]:
    """按已审计顶部动作与本流程回复锚点识别内部出站产物索引。

    仅处理同会话且在最近入站之后已审计 ``performed`` 的顶部动作。旧现场优先
    关联同 operation 已核验自动回复（holding/占位文本）作为时间锚点：锚点之前
    尚未记录的视口出站最多按已执行顶部动作类别数归属内部产物；超出类别数说明
    夹有真正外部人工文本，整段不归属，保留 answered_external 保护。时间戳可读
    且与动作钟点不符的文本不归属。无回复锚点时只接受与动作钟点明确一致或
    已由库内记录覆盖的产物；卡片结构由动作层分类为 CARD，不作为人工文本。
    """

    performed = [
        action for action in top_action_context.actions
        if action.state == "performed" and action.action_type in _TOP_ACTION_KINDS
    ]
    if not performed:
        return set()
    latest_at = top_action_context.latest_inbound_at
    actions = [
        action for action in performed
        if not latest_at or (
            isinstance(action.action_at, str) and action.action_at >= latest_at
        )
    ]
    if not actions:
        return set()
    kinds = {_TOP_ACTION_KINDS[action.action_type] for action in actions}
    action_minutes = {
        minute for minute in (_clock_minute(action.action_at) for action in actions)
        if minute is not None
    }
    reply_keys = top_action_context.reply_outbound_keys
    anchor: int | None = None
    if reply_keys:
        for index in range(inbound_index + 1, len(messages)):
            message = messages[index]
            if message.direction != MessageDirection.OUTBOUND:
                continue
            _key, recorded, matched_key = matches.get(index, (None, False, None))
            if recorded and matched_key is not None and matched_key in reply_keys:
                anchor = index
                break
    candidates: list[int] = []
    for index in range(inbound_index + 1, len(messages)):
        message = messages[index]
        if message.direction != MessageDirection.OUTBOUND or not message.content:
            continue
        key, recorded, _matched = matches.get(index, (None, False, None))
        if recorded or key is None:
            continue
        if pending_outgoing_text is not None and message.content.strip() == pending_outgoing_text.strip():
            continue
        if anchor is not None and index >= anchor:
            continue
        candidates.append(index)
    if anchor is not None:
        eligible = [
            index for index in candidates
            if not action_minutes
            or (minute := _clock_minute(messages[index].timestamp_text)) is None
            or minute in action_minutes
        ]
        if not eligible or len(eligible) > len(kinds):
            return set()
        return set(eligible)
    if not action_minutes:
        return set()
    matched: list[int] = []
    for index in candidates:
        minute = _clock_minute(messages[index].timestamp_text)
        if minute is not None and minute in action_minutes:
            matched.append(index)
    if not matched or len(matched) > len(kinds):
        return set()
    return set(matched)


def _outbound_view_status(
    messages: list[Message],
    *,
    ref: ConversationRef,
    conversation_key: str,
    known_outbound_keys: frozenset[str],
    known_outbound_messages: tuple[KnownOutboundMessage, ...],
    top_action_context: TopActionContext | None = None,
) -> dict[int, tuple[str | None, bool]]:
    """返回视口出站键与是否已知（库内记录或本流程顶部动作内部产物）。"""

    matches = _outbound_view_matches(
        messages, ref=ref, conversation_key=conversation_key,
        known_outbound_keys=known_outbound_keys,
        known_outbound_messages=known_outbound_messages,
    )
    context = top_action_context or TopActionContext()
    inbound_index = max(
        (index for index, message in enumerate(messages)
         if message.direction == MessageDirection.INBOUND and message.content),
        default=-1,
    )
    artifacts = _top_action_artifact_indexes(
        messages, ref=ref, conversation_key=conversation_key,
        inbound_index=inbound_index, matches=matches,
        pending_outgoing_text=None, top_action_context=context,
    )
    return {
        index: (key, recorded or index in artifacts)
        for index, (key, recorded, _matched) in matches.items()
    }


def _collect_unmatched_outbounds(
    messages: list[Message],
    *,
    ref: ConversationRef,
    conversation_key: str,
    known_outbound_keys: frozenset[str],
    known_outbound_messages: tuple[KnownOutboundMessage, ...],
    pending_outgoing_text: str | None,
    top_action_context: TopActionContext,
    after_index: int | None = None,
) -> tuple[list[tuple[int, str, str, str]], bool]:
    """按索引列出指定入站之后尚未归属的文本出站键、展示文案与原始正文。"""

    inbound_index = max(
        (index for index, message in enumerate(messages)
         if message.direction == MessageDirection.INBOUND and message.content),
        default=-1,
    )
    matches = _outbound_view_matches(
        messages, ref=ref, conversation_key=conversation_key,
        known_outbound_keys=known_outbound_keys,
        known_outbound_messages=known_outbound_messages,
    )
    artifacts = _top_action_artifact_indexes(
        messages, ref=ref, conversation_key=conversation_key,
        inbound_index=inbound_index, matches=matches,
        pending_outgoing_text=pending_outgoing_text,
        top_action_context=top_action_context,
    )
    unmatched: list[tuple[int, str, str, str]] = []
    start_index = inbound_index if after_index is None else after_index
    for index in range(start_index + 1, len(messages)):
        message = messages[index]
        if message.direction != MessageDirection.OUTBOUND or not message.content:
            continue
        key, recorded, _matched = matches.get(index, (None, False, None))
        if recorded or index in artifacts:
            continue
        if key is None:
            return [], True
        if pending_outgoing_text is not None and message.content.strip() == pending_outgoing_text.strip():
            continue
        if message.type.value == "text":
            unmatched.append((index, key, message.content.strip(), message.content))
    return unmatched, False


def _find_unmatched_outbound(
    messages: list[Message],
    *,
    ref: ConversationRef,
    conversation_key: str,
    known_outbound_keys: frozenset[str],
    known_outbound_messages: tuple[KnownOutboundMessage, ...],
    pending_outgoing_text: str | None,
    top_action_context: TopActionContext,
    after_index: int | None = None,
) -> tuple[list[str], list[str], list[str], bool]:
    """返回指定入站后仍未归属的文本出站键、展示文本、原始正文及身份缺失标志。

    ``after_index`` 缺省沿用最新入站之后；unknown_send 与已发送核对可传目标
    入站索引，以核对目标入站之后的全部未记录文本出站。
    """

    records, identity_unavailable = _collect_unmatched_outbounds(
        messages, ref=ref, conversation_key=conversation_key,
        known_outbound_keys=known_outbound_keys,
        known_outbound_messages=known_outbound_messages,
        pending_outgoing_text=pending_outgoing_text,
        top_action_context=top_action_context, after_index=after_index,
    )
    if identity_unavailable:
        return [], [], [], True
    return (
        [record[1] for record in records],
        [record[2] for record in records],
        [record[3] for record in records],
        False,
    )


def _history_signature(messages: Iterable[Message]) -> tuple[tuple, ...]:
    """保留所有消息（含系统行、卡片与日期分隔）的视口顺序签名。"""

    return tuple(_stable_message_key(message) for message in messages)


_NON_TEXT_CONTEXT_TYPES = frozenset({
    MessageType.CARD, MessageType.IMAGE, MessageType.VOICE,
})
# 历史扫描遇到页面回弹、滚动未生效或已看过视口时的有界重试次数。
_HISTORY_SCROLL_RETRY_LIMIT = 3


def _history_boundary_fragment(message: Message) -> bool:
    """识别视口首/尾被裁切后只剩空壳的未解析非文本节点。

    真机 XML 给出的是已裁切到可见区的 bounds，局部卡片可能表现为方向未知、
    类型为卡片/图片/语音却无正文、无平台 ID 且无几何越界标记；仅视口首/尾
    至多各一个此类空残片按边界裁切排除，内部或带平台 ID 的同形节点仍拒绝。
    """

    return (
        not message.boundary_clipped
        and not message.message_id
        and not (message.content or "").strip()
        and message.direction == MessageDirection.UNKNOWN
        and message.type in _NON_TEXT_CONTEXT_TYPES
    )


@dataclass(frozen=True)
class _HistoryEntry:
    """保存历史视口内一条可参与拼接的消息及边界裁切/可用标记。"""

    message: Message
    clipped: bool
    usable: bool
    anchor_key: tuple | None


@dataclass(frozen=True)
class _HistoryViewport:
    """保存规整后的历史视口条目、无裁切进度签名与完整帧指纹。"""

    entries: tuple[_HistoryEntry, ...]
    signature: tuple[tuple, ...]
    fingerprint: tuple


def _history_view_entries(
    view: ConversationView,
    *,
    allow_geometry_clipped: bool = False,
) -> tuple[_HistoryViewport | None, str | None]:
    """把历史视口规整为可拼接条目，容忍跨视口长消息与大卡片局部裁切。

    视口内部裁切/空残片、空 TEXT、未知方向 TEXT、未知类型/方向、显式内容
    截断标记与重复平台 ID 仍拒绝；解析器明确标记单节点几何裁切时，调用方可
    开启 ``allow_geometry_clipped`` 按局部条目规则处理（字段完整可作业务/上下文
    证据，空/不完整无 ID 节点忽略），缺少单节点标记的旧调用仍拒绝。首/尾
    ``boundary_clipped`` 条目若字段完整（方向已知的 TEXT 或带正文的非文本
    上下文）可作为可用业务/上下文证据参与重叠与最终序列；字段不完整的裁切
    条目仅有平台 ID 时作为锚点、无 ID 时忽略，不伪造正文。无文本非文本空壳
    有平台 ID 时作上下文锚点、无 ID 忽略；仅日期/时间/送达状态元数据文本在
    无平台 ID 时按 SYSTEM 上下文处理，不冒充业务消息。方向未知但类型明确为
    非文本且正文非空仍作为合法上下文。
    """

    raw = list(view.messages)
    if not raw:
        return None, "history_view_incomplete"
    if any(
        marker != "message_type_unresolved"
        and not (
            marker == "message_geometry_clipped" and allow_geometry_clipped
        )
        for marker in view.missing_or_truncated
    ):
        return None, "history_view_incomplete"
    message_ids = [message.message_id for message in raw if message.message_id]
    if len(message_ids) != len(set(message_ids)):
        return None, "history_identity_ambiguous"
    last_index = len(raw) - 1
    fragment_indices: set[int] = set()
    for index, message in enumerate(raw):
        if message.boundary_clipped and index not in {0, last_index}:
            return None, "history_view_incomplete"
    scan_index = 0
    while scan_index <= last_index and _history_boundary_fragment(raw[scan_index]):
        fragment_indices.add(scan_index)
        scan_index += 1
    scan_index = last_index
    while scan_index >= 0 and _history_boundary_fragment(raw[scan_index]):
        fragment_indices.add(scan_index)
        scan_index -= 1
    clipped_unknown = any(
        message.boundary_clipped and message.type == MessageType.UNKNOWN
        for message in raw
    )
    unresolved_type = False
    entries: list[_HistoryEntry] = []
    for index, message in enumerate(raw):
        if index in fragment_indices:
            continue
        content = (message.content or "").strip()
        clipped = message.boundary_clipped or (
            allow_geometry_clipped and message.geometry_clipped
        )
        if (
            message.type == MessageType.TEXT and not message.message_id
            and _is_system_metadata_text(content)
        ):
            metadata_message = (
                message
                if message.direction == MessageDirection.SYSTEM
                else replace(message, direction=MessageDirection.SYSTEM)
            )
            entries.append(_HistoryEntry(
                metadata_message, clipped, True,
                _stable_message_key(metadata_message),
            ))
            continue
        if (
            message.type in _NON_TEXT_CONTEXT_TYPES and not content
            and message.direction not in {
                MessageDirection.INBOUND, MessageDirection.OUTBOUND,
            }
        ):
            # 无文本非消息节点（卡片/图片/语音空壳）不冒充业务消息：有平台 ID
            # 时作为可识别上下文锚点，无 ID 时按无法定位的局部/空节点忽略。
            if message.message_id:
                entries.append(_HistoryEntry(
                    message, clipped, True, ("id", message.message_id),
                ))
            continue
        valid = True
        if message.direction == MessageDirection.UNKNOWN and (
            message.type not in _NON_TEXT_CONTEXT_TYPES or not content
        ):
            valid = False
        if message.type == MessageType.UNKNOWN:
            if clipped or message.direction in {
                MessageDirection.INBOUND, MessageDirection.OUTBOUND,
            } or not content:
                valid = False
            else:
                unresolved_type = True
        if message.type == MessageType.TEXT and not content:
            valid = False
        if clipped:
            if valid:
                key = (
                    ("id", message.message_id)
                    if message.message_id else _stable_message_key(message)
                )
                entries.append(_HistoryEntry(message, True, True, key))
            elif message.message_id:
                entries.append(_HistoryEntry(
                    message, True, False, ("id", message.message_id),
                ))
            elif message.geometry_clipped and not message.boundary_clipped:
                return None, "history_view_incomplete"
            # 无 ID 且字段不完整的裁切局部节点无法提供身份或业务证据，忽略。
            continue
        if not valid:
            return None, "history_view_incomplete"
        key = (
            ("id", message.message_id)
            if message.message_id else _stable_message_key(message)
        )
        entries.append(_HistoryEntry(message, False, True, key))
    if "message_type_unresolved" in view.missing_or_truncated and (
        not clipped_unknown or unresolved_type
    ):
        return None, "history_view_incomplete"
    if not entries or not any(entry.usable for entry in entries):
        return None, "history_view_incomplete"
    signature = tuple(
        _stable_message_key(entry.message)
        for entry in entries
        if entry.usable and not entry.clipped
    )
    fingerprint = tuple(
        (
            entry.anchor_key, entry.clipped, entry.usable,
            entry.message.direction, entry.message.type,
            entry.message.content, entry.message.timestamp_text,
            entry.message.bounds,
        )
        for entry in entries
    )
    return _HistoryViewport(tuple(entries), signature, fingerprint), None


def _history_complete_messages(
    view: ConversationView,
) -> tuple[list[Message] | None, str | None]:
    """把历史视口规整为不含边界裁切/空残片的完整消息序列（兼容既有入口）。"""

    frame, problem = _history_view_entries(view)
    if problem is not None:
        return None, problem
    assert frame is not None
    complete = [
        entry.message for entry in frame.entries
        if entry.usable and not entry.clipped
    ]
    if not complete:
        return None, "history_view_incomplete"
    return complete, None


def _history_context_partial_match(
    older: _HistoryEntry, newer: _HistoryEntry,
) -> bool:
    """识别同类型非文本上下文卡片的无 ID 局部正文（子串）跨视口锚点。"""

    if older.anchor_key is None or newer.anchor_key is None:
        return False
    if older.anchor_key == newer.anchor_key:
        return False
    old_message, new_message = older.message, newer.message
    if old_message.message_id or new_message.message_id:
        return False
    if not (older.usable and newer.usable):
        return False
    if old_message.type not in _NON_TEXT_CONTEXT_TYPES:
        return False
    if old_message.type != new_message.type:
        return False
    if old_message.direction != new_message.direction:
        if (
            old_message.direction != MessageDirection.UNKNOWN
            and new_message.direction != MessageDirection.UNKNOWN
        ):
            return False
    if not (older.clipped or newer.clipped):
        return False
    old_content = (old_message.content or "").strip()
    new_content = (new_message.content or "").strip()
    if not old_content or not new_content:
        return False
    return old_content in new_content or new_content in old_content


def _history_entries_match(older: _HistoryEntry, newer: _HistoryEntry) -> bool:
    """判断两条消息是否可作为同一锚点对齐（精确稳定键或裁切上下文局部正文）。"""

    if older.anchor_key is not None and older.anchor_key == newer.anchor_key:
        return True
    return _history_context_partial_match(older, newer)


def _history_entry_conflict(older: _HistoryEntry, newer: _HistoryEntry) -> bool:
    """判断同锚点两条消息是否字段冲突；同一平台 ID 的局部裁切上下文可补全。"""

    if _history_context_partial_match(older, newer):
        return False
    if older.anchor_key is None or older.anchor_key != newer.anchor_key:
        return True
    old_message, new_message = older.message, newer.message
    if older.usable != newer.usable:
        return False
    if not older.usable:
        return False
    same_context_type = (
        old_message.type in _NON_TEXT_CONTEXT_TYPES
        and new_message.type == old_message.type
        and (older.clipped or newer.clipped)
    )
    if old_message.direction != new_message.direction:
        if not (
            same_context_type
            and (
                old_message.direction == MessageDirection.UNKNOWN
                or new_message.direction == MessageDirection.UNKNOWN
            )
        ):
            return True
    if old_message.type != new_message.type:
        if not same_context_type:
            return True
    if old_message.content != new_message.content:
        if same_context_type:
            return False
        if older.usable and newer.usable:
            return True
    return False


def _history_overlap_conflict(
    older: list[_HistoryEntry], merged: list[_HistoryEntry], overlap: int,
) -> bool:
    """确认重叠区间内同锚点消息字段兼容，不把冲突内容对齐。"""

    if overlap <= 0:
        return False
    return any(
        _history_entry_conflict(old_entry, new_entry)
        for old_entry, new_entry in zip(older[-overlap:], merged[:overlap])
    )


def _history_overlap_length(
    older: list[_HistoryEntry], merged: list[_HistoryEntry],
) -> int:
    """返回较旧视口后缀与已收集前缀的最长可识别锚点重叠长度。"""

    max_overlap = min(len(older), len(merged))
    if max_overlap <= 0:
        return 0
    for size in range(max_overlap, 0, -1):
        if all(
            _history_entries_match(old_entry, new_entry)
            for old_entry, new_entry in zip(older[-size:], merged[:size])
        ):
            return size
    return 0


def _history_entries_contained(
    older: list[_HistoryEntry], merged: list[_HistoryEntry],
) -> tuple[bool, bool]:
    """识别回弹到已收集区域内的视口；返回是否命中及命中区间是否字段冲突。"""

    if not older or len(older) > len(merged):
        return False, False
    for start in range(len(merged) - len(older) + 1):
        window = merged[start:start + len(older)]
        if all(
            _history_entries_match(old_entry, new_entry)
            for old_entry, new_entry in zip(older, window)
        ):
            return True, _history_overlap_conflict(older, window, len(older))
    return False, False


def _history_merge_entry(
    older: _HistoryEntry, newer: _HistoryEntry,
) -> _HistoryEntry:
    """合并同一消息的多次观察，优先采用未裁切完整证据，保留上下文较长正文。"""

    if not older.usable and newer.usable:
        return newer
    if older.usable and not newer.usable:
        return older
    if older.clipped and not newer.clipped:
        return newer
    if newer.clipped and not older.clipped:
        return older
    if (
        older.usable and newer.usable
        and older.message.type in _NON_TEXT_CONTEXT_TYPES
        and older.message.type == newer.message.type
        and len((older.message.content or "")) > len((newer.message.content or ""))
    ):
        return older
    return newer


def _history_usable_messages(entries: Iterable[_HistoryEntry]) -> list[Message]:
    """从已拼接条目中取出可用消息序列，排除仅作锚点或残片的局部节点。"""

    return [entry.message for entry in entries if entry.usable]


def _history_target_candidates(
    messages: list[Message],
    *,
    request: InboxVerifyInput,
    ref: ConversationRef,
    target_content: str | None,
) -> tuple[list[int], str | None]:
    """按目标键/正文唯一识别目标入站；重复命中或身份冲突返回歧义原因。"""

    namespace = _message_namespace(ref, request.conversation_key)
    key_matches: list[int] = []
    matched: list[int] = []
    for index, message in enumerate(messages):
        if (message.direction != MessageDirection.INBOUND
                or message.type != MessageType.TEXT or not message.content):
            continue
        key_match = bool(message.message_id) and (
            _message_key(namespace, ("id", message.message_id)) == request.message_key
        )
        content_match = target_content is not None and message.content == target_content
        if key_match:
            key_matches.append(index)
        if key_match or content_match:
            matched.append(index)
    if len(key_matches) > 1 or len(matched) > 1:
        return [], "history_identity_ambiguous"
    if not matched:
        return [], None
    index = matched[0]
    candidate = messages[index]
    if candidate.message_id and (
        _message_key(namespace, ("id", candidate.message_id)) != request.message_key
    ):
        return [], "history_identity_ambiguous"
    if target_content is not None and candidate.content != target_content:
        return [], "history_identity_ambiguous"
    return [index], None


def _history_failure(
    request: InboxVerifyInput,
    reason: str,
    *,
    scope: str | None = None,
    evidence: str | None = None,
    draft_sha256: str | None = None,
    restore: str = "not_needed",
    exhausted: bool = False,
    latest: str | None = None,
    target_visible: bool = False,
    outbound_after: Iterable[str] = (),
    outbound_after_texts: Iterable[str] = (),
    outbound_after_contents: Iterable[str] = (),
    outbound_after_identity_unavailable: bool = False,
) -> InboxVerifyResult:
    """以稳定 blocked 原因返回历史扫描失败且不伪造顺序或出站证据。"""

    return _result(
        request, "blocked", reason, latest=latest, scope=scope,
        complete=False, exhausted=exhausted, restore=restore, evidence=evidence,
        draft_sha256=draft_sha256, target_inbound_visible=target_visible,
        outbound_after=list(outbound_after),
        outbound_after_texts=list(outbound_after_texts),
        outbound_after_contents=list(outbound_after_contents),
        outbound_after_identity_unavailable=outbound_after_identity_unavailable,
    )


def _verify_chat_history(
    actions: BossActions,
    request: InboxVerifyInput,
    *,
    deadline: float,
    ref: ConversationRef,
    view: ConversationView,
    latest: str | None,
    draft_sha256: str | None,
    restore: str,
    known_outbound_keys: frozenset[str],
    known_outbound_messages: tuple[KnownOutboundMessage, ...],
    pending_outgoing_text: str | None,
    top_action_context: TopActionContext,
    target_inbound_content: str | None,
) -> InboxVerifyResult:
    """从已验证最新尾部向上有界读取历史，按序拼接目标入站之后的完整出站证据。

    相邻视口除完整消息重叠外，也允许首/尾可识别的局部裁切长消息或大卡片作为
    锚点补全并去重；页面回弹、滚动未生效或短暂回到已看视口时在剩余预算与有界
    次数内继续重试，达到重试/滚动上限或确认断档仍返回稳定 blocked 原因。
    """

    tail_frame, problem = _history_view_entries(
        view,
        allow_geometry_clipped=any(
            message.geometry_clipped for message in view.messages
        ),
    )
    tail_evidence = view.context_ref
    if problem is None and (
        view.messages[-1].boundary_clipped
        or view.messages[-1].geometry_clipped
        or _history_boundary_fragment(view.messages[-1])
    ):
        # 尾部视口最后一条被边界裁切/只剩空壳时无法证明没有更新的消息，不能作为已证尾部。
        problem = "history_view_incomplete"
    if problem is not None:
        return _history_failure(
            request, problem, scope=view.read_scope, evidence=tail_evidence,
            draft_sha256=draft_sha256, restore=restore, latest=latest,
        )
    assert tail_frame is not None
    merged_entries = list(tail_frame.entries)
    merged_messages = _history_usable_messages(merged_entries)
    current = view
    current_signature = tail_frame.signature
    current_fingerprint = tail_frame.fingerprint
    seen_fingerprints = {current_fingerprint}
    evidence = view.context_ref
    latest = _target_message_key(
        merged_messages, ref=ref, conversation_key=request.conversation_key,
        history_start=view.history_start_visible,
    ) or latest
    target_indexes, target_error = _history_target_candidates(
        merged_messages, request=request, ref=ref, target_content=target_inbound_content,
    )
    if target_error is not None:
        return _history_failure(
            request, target_error, scope=current.read_scope, evidence=evidence,
            draft_sha256=draft_sha256, restore=restore, latest=latest,
        )
    if not target_indexes and view.history_start_visible is not True:
        scan_steps = 0
        retry_streak = 0
        while True:
            if _remaining(deadline) <= 0:
                return _history_failure(
                    request, "budget_exhausted", scope=current.read_scope,
                    evidence=evidence, draft_sha256=draft_sha256, restore=restore,
                    exhausted=True, latest=latest,
                )
            if scan_steps >= _HISTORY_SCAN_SCROLL_LIMIT:
                return _history_failure(
                    request, "history_scan_limit_reached", scope=current.read_scope,
                    evidence=evidence, draft_sha256=draft_sha256, restore=restore,
                    latest=latest,
                )
            try:
                older_view = actions.scroll_conversation(
                    "up", timeout_s=_remaining(deadline), expected_ref=ref,
                    swipe_fraction=_HISTORY_SCAN_SWIPE_FRACTION,
                    swipe_duration_ms=_HISTORY_SCAN_SWIPE_DURATION_MS,
                )
            except BossActionError as error:
                reason = (
                    "budget_exhausted" if error.reason == "timeout"
                    else (error.reason or "action_failed")
                )
                return _history_failure(
                    request, reason, scope=current.read_scope, evidence=evidence,
                    draft_sha256=draft_sha256, restore=restore,
                    exhausted=reason == "budget_exhausted", latest=latest,
                )
            scan_steps += 1
            older_frame, problem = _history_view_entries(
                older_view,
                allow_geometry_clipped=any(
                    message.geometry_clipped for message in older_view.messages
                ),
            )
            if problem is not None:
                if problem == "history_view_incomplete":
                    retry_streak += 1
                    if retry_streak < _HISTORY_SCROLL_RETRY_LIMIT:
                        continue
                return _history_failure(
                    request, problem, scope=older_view.read_scope,
                    evidence=older_view.context_ref or evidence,
                    draft_sha256=draft_sha256, restore=restore, latest=latest,
                )
            assert older_frame is not None
            older_signature = older_frame.signature
            older_fingerprint = older_frame.fingerprint

            def retry_or_fail(reason: str) -> InboxVerifyResult | None:
                """对回弹/无进展在有限次数内继续尝试，耗尽返回稳定 blocked。"""

                nonlocal retry_streak
                retry_streak += 1
                if retry_streak < _HISTORY_SCROLL_RETRY_LIMIT:
                    return None
                return _history_failure(
                    request, reason, scope=older_view.read_scope,
                    evidence=older_view.context_ref or evidence,
                    draft_sha256=draft_sha256, restore=restore, latest=latest,
                )

            if (
                older_signature == current_signature
                and older_fingerprint == current_fingerprint
            ):
                reason = (
                    "history_target_not_found"
                    if older_view.history_start_visible is True
                    else "history_scroll_no_progress"
                )
                failed = retry_or_fail(reason)
                if failed is not None:
                    return failed
                continue
            if older_fingerprint in seen_fingerprints:
                failed = retry_or_fail("history_scroll_no_progress")
                if failed is not None:
                    return failed
                continue
            overlap = _history_overlap_length(older_frame.entries, merged_entries)
            if overlap == 0:
                if older_signature == current_signature:
                    failed = retry_or_fail("history_scroll_no_progress")
                    if failed is not None:
                        return failed
                    continue
                contained, conflict = _history_entries_contained(
                    list(older_frame.entries), merged_entries,
                )
                if contained:
                    if conflict:
                        return _history_failure(
                            request, "history_identity_ambiguous",
                            scope=older_view.read_scope,
                            evidence=older_view.context_ref or evidence,
                            draft_sha256=draft_sha256, restore=restore, latest=latest,
                        )
                    failed = retry_or_fail("history_scroll_no_progress")
                    if failed is not None:
                        return failed
                    continue
                return _history_failure(
                    request, "history_viewport_gap", scope=older_view.read_scope,
                    evidence=older_view.context_ref or evidence,
                    draft_sha256=draft_sha256, restore=restore, latest=latest,
                )
            if _history_overlap_conflict(
                list(older_frame.entries), merged_entries, overlap,
            ):
                return _history_failure(
                    request, "history_identity_ambiguous", scope=older_view.read_scope,
                    evidence=older_view.context_ref or evidence,
                    draft_sha256=draft_sha256, restore=restore, latest=latest,
                )
            older_entries = list(older_frame.entries)
            new_entries = older_entries[:-overlap]
            overlap_pairs = list(zip(
                older_entries[-overlap:], merged_entries[:overlap],
            ))
            combined = [
                _history_merge_entry(old_entry, new_entry)
                for old_entry, new_entry in overlap_pairs
            ]
            upgraded = any(
                (not old_entry.clipped and new_entry.clipped)
                or (old_entry.usable and not new_entry.usable)
                for old_entry, new_entry in overlap_pairs
            )
            if not new_entries and not upgraded:
                geometry_progress = older_fingerprint != current_fingerprint
                if not geometry_progress:
                    failed = retry_or_fail("history_scroll_no_progress")
                    if failed is not None:
                        return failed
                    continue
            candidate_entries = new_entries + combined + merged_entries[overlap:]
            message_ids = [
                entry.message.message_id for entry in candidate_entries
                if entry.message.message_id
            ]
            if len(message_ids) != len(set(message_ids)):
                return _history_failure(
                    request, "history_identity_ambiguous", scope=older_view.read_scope,
                    evidence=older_view.context_ref or evidence,
                    draft_sha256=draft_sha256, restore=restore, latest=latest,
                )
            merged_entries = candidate_entries
            merged_messages = _history_usable_messages(merged_entries)
            current = older_view
            current_signature = older_signature
            current_fingerprint = older_fingerprint
            retry_streak = 0
            seen_fingerprints.add(older_fingerprint)
            evidence = older_view.context_ref or evidence
            merged_latest = _target_message_key(
                merged_messages, ref=ref, conversation_key=request.conversation_key,
                history_start=older_view.history_start_visible,
            )
            if merged_latest is not None:
                latest = merged_latest
            target_indexes, target_error = _history_target_candidates(
                merged_messages, request=request, ref=ref,
                target_content=target_inbound_content,
            )
            if target_error is not None:
                return _history_failure(
                    request, target_error, scope=current.read_scope, evidence=evidence,
                    draft_sha256=draft_sha256, restore=restore, latest=latest,
                )
            if target_indexes:
                break
            if older_view.history_start_visible is True:
                return _history_failure(
                    request, "history_target_not_found", scope=current.read_scope,
                    evidence=evidence, draft_sha256=draft_sha256, restore=restore,
                    latest=latest,
                )
    if not target_indexes:
        return _history_failure(
            request, "history_target_not_found", scope=current.read_scope,
            evidence=evidence, draft_sha256=draft_sha256, restore=restore,
            latest=latest,
        )
    target_index = target_indexes[0]
    after_records, after_identity_unavailable = _collect_unmatched_outbounds(
        merged_messages, ref=ref, conversation_key=request.conversation_key,
        known_outbound_keys=known_outbound_keys,
        known_outbound_messages=known_outbound_messages,
        pending_outgoing_text=pending_outgoing_text,
        top_action_context=top_action_context, after_index=target_index,
    )
    overall_records, overall_identity_unavailable = _collect_unmatched_outbounds(
        merged_messages, ref=ref, conversation_key=request.conversation_key,
        known_outbound_keys=known_outbound_keys,
        known_outbound_messages=known_outbound_messages,
        pending_outgoing_text=pending_outgoing_text,
        top_action_context=top_action_context,
    )
    after_keys = [record[1] for record in after_records]
    after_texts = [record[2] for record in after_records]
    after_contents = [record[3] for record in after_records]
    overall_keys = [record[1] for record in overall_records]
    overall_texts = [record[2] for record in overall_records]
    if after_identity_unavailable or overall_identity_unavailable:
        return _history_failure(
            request, "outbound_identity_unavailable", scope=current.read_scope,
            evidence=evidence, draft_sha256=draft_sha256, restore=restore,
            latest=latest, target_visible=True, outbound_after=after_keys,
            outbound_after_texts=after_texts, outbound_after_contents=after_contents,
            outbound_after_identity_unavailable=after_identity_unavailable,
        )
    if len(after_records) == 1:
        reply_index = after_records[0][0]
        last_business_index = max(
            (index for index, message in enumerate(merged_messages)
             if message.direction != MessageDirection.SYSTEM),
            default=-1,
        )
        if last_business_index != reply_index:
            return _history_failure(
                request, "latest_tail_changed", scope=current.read_scope,
                evidence=evidence, draft_sha256=draft_sha256, restore=restore,
                latest=latest, target_visible=True, outbound_after=after_keys,
                outbound_after_texts=after_texts, outbound_after_contents=after_contents,
            )
    return _result(
        request, "verified", "answered_external" if overall_keys else None,
        latest=latest, outbound=overall_keys, outbound_texts=overall_texts,
        scope="current_viewport_plus_history", complete=True, restore=restore,
        evidence=evidence, draft_sha256=draft_sha256, target_inbound_visible=True,
        outbound_after=after_keys, outbound_after_texts=after_texts,
        outbound_after_contents=after_contents,
        outbound_after_identity_unavailable=after_identity_unavailable,
    )


def _visible_target_inbound_index(
    messages: list[Message],
    *,
    request: InboxVerifyInput,
    ref: ConversationRef,
    history_start: bool,
) -> int | None:
    """按采集同一消息键规则返回目标入站在当前视口中的索引，不可证实返回 None。"""

    status, _, segment, identities = _analyze_snapshot(
        messages, history_start=history_start, conversation_key=request.conversation_key,
    )
    if status != "performed":
        return None
    namespace = _message_namespace(ref, request.conversation_key)
    for index, identity in zip(segment, identities):
        if _message_key(namespace, identity) == request.message_key:
            return index
    return None


def _verify_chat(
    actions: BossActions,
    request: InboxVerifyInput,
    *,
    deadline: float,
    ref: ConversationRef,
    known_outbound_keys: frozenset[str],
    known_outbound_messages: tuple[KnownOutboundMessage, ...],
    pending_outgoing_text: str | None,
    restore: str,
    top_action_context: TopActionContext = TopActionContext(),
    history_scan: bool = False,
    target_inbound_content: str | None = None,
) -> InboxVerifyResult:
    """核对会话身份、最新尾部与未记录人工出站；手动回复面向整个会话，不绑定旧目标消息。"""

    located = actions.locate_message(timeout_s=_remaining(deadline), ref=ref)
    if located.status != "found":
        if located.status in {"identity_mismatch", "identity_unavailable"}:
            return _result(request, "blocked", located.status, restore=restore)
        return _result(request, "blocked", "unsupported_page", restore=restore)
    view = actions.read_conversation(timeout_s=_remaining(deadline), expected_ref=ref)
    draft_sha256 = chat_input_draft_sha256(view.ui_xml)
    tail_proved = view.latest_tail_visible is True
    if not tail_proved:
        # 真机 XML 无尾部标记：以下滚签名不变补足尾部证据，再以沉降视图核对最新上下文。
        settled, tail_proved = _prove_latest_tail(actions, view, deadline=deadline, ref=ref)
        if not tail_proved:
            reason_latest = _target_message_key(
                list(view.messages), ref=ref, conversation_key=request.conversation_key,
                history_start=view.history_start_visible,
            )
            if history_scan:
                return _history_failure(
                    request, "latest_tail_not_visible", scope=view.read_scope,
                    evidence=view.context_ref, draft_sha256=draft_sha256,
                    restore=restore, latest=reason_latest,
                )
            return _result(
                request, "unverified", "latest_tail_not_visible",
                latest=reason_latest,
                scope=view.read_scope, restore=restore, evidence=view.context_ref,
                draft_sha256=draft_sha256,
            )
        view = settled
        draft_sha256 = chat_input_draft_sha256(view.ui_xml) or draft_sha256
    latest = _target_message_key(
        list(view.messages), ref=ref, conversation_key=request.conversation_key,
        history_start=view.history_start_visible,
    )
    if history_scan:
        return _verify_chat_history(
            actions, request, deadline=deadline, ref=ref, view=view, latest=latest,
            draft_sha256=draft_sha256, restore=restore,
            known_outbound_keys=known_outbound_keys,
            known_outbound_messages=known_outbound_messages,
            pending_outgoing_text=pending_outgoing_text,
            top_action_context=top_action_context,
            target_inbound_content=target_inbound_content,
        )
    if not _business_signature(view.messages):
        return _result(
            request, "unverified", "target_message_unavailable", latest=None,
            scope=view.read_scope, restore=restore, evidence=view.context_ref,
            draft_sha256=draft_sha256,
        )
    # 目标旧消息可能已滚出视口，或其后已有同一轮连续入站；手动回复是会话级授权，
    # 只以最新入站之后未记录的人工出站判断是否已由人工在手机答复。
    messages = list(view.messages)
    target_index = _visible_target_inbound_index(
        messages, request=request, ref=ref, history_start=view.history_start_visible,
    )
    after_keys: list[str] = []
    after_texts: list[str] = []
    after_contents: list[str] = []
    after_identity_unavailable = False
    if target_index is not None:
        after_keys, after_texts, after_contents, after_identity_unavailable = _find_unmatched_outbound(
            messages, ref=ref, conversation_key=request.conversation_key,
            known_outbound_keys=known_outbound_keys,
            known_outbound_messages=known_outbound_messages,
            pending_outgoing_text=pending_outgoing_text,
            top_action_context=top_action_context, after_index=target_index,
        )
    unmatched, unmatched_texts, _unmatched_contents, identity_unavailable = _find_unmatched_outbound(
        messages, ref=ref, conversation_key=request.conversation_key,
        known_outbound_keys=known_outbound_keys,
        known_outbound_messages=known_outbound_messages,
        pending_outgoing_text=pending_outgoing_text,
        top_action_context=top_action_context,
    )
    target_fields = {
        "target_inbound_visible": target_index is not None,
        "outbound_after": after_keys,
        "outbound_after_texts": after_texts,
        "outbound_after_contents": after_contents,
        "outbound_after_identity_unavailable": after_identity_unavailable,
    }
    if identity_unavailable:
        return _result(
            request, "unverified", "outbound_identity_unavailable", latest=latest,
            scope=view.read_scope, restore=restore, evidence=view.context_ref,
            draft_sha256=draft_sha256, **target_fields,
        )
    if unmatched:
        return _result(
            request, "verified", "answered_external", latest=latest, outbound=unmatched,
            outbound_texts=unmatched_texts,
            scope=view.read_scope, restore=restore, evidence=view.context_ref,
            draft_sha256=draft_sha256, **target_fields,
        )
    return _result(
        request, "verified", None, latest=latest, scope=view.read_scope,
        restore=restore, evidence=view.context_ref, draft_sha256=draft_sha256,
        **target_fields,
    )


def _verify_chat_freshness(
    actions: BossActions,
    request: InboxVerifyInput,
    *,
    deadline: float,
    ref: ConversationRef,
    known_outbound_keys: frozenset[str],
    known_outbound_messages: tuple[KnownOutboundMessage, ...],
    pending_outgoing_text: str | None,
    top_action_context: TopActionContext = TopActionContext(),
) -> InboxVerifyResult:
    """在已核验的当前聊天只读核对一次，不导航、不滚动，避免改变输入后待点击布局。"""

    try:
        view = actions.read_conversation(
            timeout_s=_remaining(deadline), expected_ref=ref,
        )
    except BossActionError as error:
        return _result(request, "blocked", error.reason)
    draft_sha256 = chat_input_draft_sha256(view.ui_xml)
    if view.latest_tail_visible is False:
        return _result(
            request, "unverified", "latest_tail_not_visible",
            scope=view.read_scope, evidence=view.context_ref,
            draft_sha256=draft_sha256,
        )
    if not _business_signature(view.messages):
        return _result(
            request, "unverified", "target_message_unavailable", latest=None,
            scope=view.read_scope, evidence=view.context_ref,
            draft_sha256=draft_sha256,
        )
    latest = _target_message_key(
        list(view.messages), ref=ref, conversation_key=request.conversation_key,
        history_start=view.history_start_visible,
    )
    unmatched, unmatched_texts, _unmatched_contents, identity_unavailable = _find_unmatched_outbound(
        list(view.messages), ref=ref, conversation_key=request.conversation_key,
        known_outbound_keys=known_outbound_keys,
        known_outbound_messages=known_outbound_messages,
        pending_outgoing_text=pending_outgoing_text,
        top_action_context=top_action_context,
    )
    if identity_unavailable:
        return _result(
            request, "unverified", "outbound_identity_unavailable", latest=latest,
            scope=view.read_scope, evidence=view.context_ref,
            draft_sha256=draft_sha256,
        )
    if unmatched:
        return _result(
            request, "verified", "answered_external", latest=latest, outbound=unmatched,
            outbound_texts=unmatched_texts,
            scope=view.read_scope, evidence=view.context_ref,
            draft_sha256=draft_sha256,
        )
    return _result(
        request, "verified", None, latest=latest, scope=view.read_scope,
        evidence=view.context_ref, draft_sha256=draft_sha256,
    )


def run_inbox_verify(
    request: InboxVerifyInput,
    *,
    actions: BossActions,
    timeout_s: float = 90.0,
    known_outbound_keys: frozenset[str] = frozenset(),
    known_outbound_messages: tuple[KnownOutboundMessage, ...] = (),
    pending_outgoing_text: str | None = None,
    freshness_only: bool = False,
    top_action_context: TopActionContext | None = None,
    defer_filter_restore: bool = False,
    scan_history_for_target: bool = False,
    target_inbound_content: str | None = None,
) -> InboxVerifyResult:
    """只读核对单条 Inbox 待办；不写库、不发送，动作均限定在绑定 serial。

    ``freshness_only=True`` 仅用于已核验目标聊天且已输入原文后的发送前检查：
    只读当前聊天一次，不导航、列表扫描或滚动，保证待点击控件布局不变。
    ``defer_filter_restore=True`` 仅供 Inbox reply 在已清除原筛选且核对通过时
    保持目标聊天打开以便发送，由调用方在发送或放弃后恢复原筛选。
    ``scan_history_for_target=True`` 仅用于显式确认已发送核对：从已证明的最新
    尾部开始向上有界只读滚动并拼接重叠视口，直到唯一找到目标入站；目标或尾部
    无法证明时返回 blocked，不猜测顺序。
    """

    if not isinstance(request, InboxVerifyInput):
        raise ValueError("inbox_verify_input_invalid")
    if type(timeout_s) not in (int, float) or timeout_s <= 0:
        raise ValueError("inbox_verify_timeout_invalid")
    if type(freshness_only) is not bool:
        raise ValueError("inbox_verify_freshness_invalid")
    if type(defer_filter_restore) is not bool:
        raise ValueError("inbox_verify_filter_defer_invalid")
    if type(scan_history_for_target) is not bool:
        raise ValueError("inbox_verify_history_scan_invalid")
    if target_inbound_content is not None and (
        not isinstance(target_inbound_content, str) or not target_inbound_content.strip()
    ):
        raise ValueError("inbox_verify_target_content_invalid")
    if freshness_only and scan_history_for_target:
        raise ValueError("inbox_verify_history_scan_conflict")
    if not isinstance(known_outbound_keys, frozenset) or any(
        not isinstance(key, str) or not key for key in known_outbound_keys
    ):
        raise ValueError("inbox_verify_outbound_keys_invalid")
    if (not isinstance(known_outbound_messages, tuple)
            or any(not isinstance(record, KnownOutboundMessage) for record in known_outbound_messages)):
        raise ValueError("inbox_verify_outbound_messages_invalid")
    if pending_outgoing_text is not None and not isinstance(pending_outgoing_text, str):
        raise ValueError("inbox_verify_pending_text_invalid")
    if top_action_context is None:
        top_action_context = TopActionContext()
    elif not isinstance(top_action_context, TopActionContext):
        raise ValueError("inbox_verify_top_action_context_invalid")
    if getattr(actions.device, "serial", None) != request.serial:
        raise ValueError("inbox_verify_serial_mismatch")
    deadline = time.monotonic() + float(timeout_s)
    ref = ConversationRef(
        message_id=request.preview_hash, contact=request.contact_name,
        company=request.company, job=request.job,
    )
    if freshness_only:
        return _verify_chat_freshness(
            actions, request, deadline=deadline, ref=ref,
            known_outbound_keys=known_outbound_keys,
            known_outbound_messages=known_outbound_messages,
            pending_outgoing_text=pending_outgoing_text,
            top_action_context=top_action_context,
        )
    original_filter: bool | None = None
    original_mode: str | None = None
    filter_cleared = False
    opened_by_service = False
    list_scan_complete = False
    restore_state = "not_needed"
    try:
        page = actions.inspect_page(timeout_s=_remaining(deadline))
        if page.kind == PageKind.CHAT:
            # 当前聊天不一定是目标会话（上次核对/人工操作可能留在其他会话）：
            # 先只读探身份，不符时回落下方列表定位路径，不直接 blocked。
            probe = actions.locate_message(timeout_s=_remaining(deadline), ref=ref)
            if probe.status not in {"identity_mismatch", "identity_unavailable"}:
                return _verify_chat(
                    actions, request, deadline=deadline, ref=ref,
                    known_outbound_keys=known_outbound_keys,
                    known_outbound_messages=known_outbound_messages,
                    pending_outgoing_text=pending_outgoing_text, restore="not_needed",
                    top_action_context=top_action_context,
                    history_scan=scan_history_for_target,
                    target_inbound_content=target_inbound_content,
                )
        if page.kind != PageKind.MESSAGES:
            page = actions.open_messages(timeout_s=_remaining(deadline))
            if page.kind != PageKind.MESSAGES:
                return _result(request, "blocked", "unsupported_page")
        listing = actions.read_conversation_list(timeout_s=_remaining(deadline))
        if listing.page is None or listing.page.kind != PageKind.MESSAGES:
            return _result(request, "blocked", "unsupported_page")
        original_filter = listing.filter_active
        if original_filter is None:
            return _result(request, "blocked", "filter_state_unknown")
        if original_filter:
            original_mode = _original_filter_mode(listing)
            try:
                cleared = actions.restore_conversation_filter(
                    original_active=False, timeout_s=_remaining(deadline),
                )
            except BossActionError as error:
                restore_state = _recover_filter_after_clear_failure(
                    actions, original_mode, deadline=deadline,
                )
                return _result(
                    request, "blocked", error.reason or "action_failed",
                    restore=restore_state,
                )
            if getattr(cleared, "filter_active", None) is not False:
                restore_state = _recover_filter_after_clear_failure(
                    actions, original_mode, deadline=deadline,
                )
                return _result(
                    request, "blocked", "filter_clear_unconfirmed",
                    restore=restore_state,
                )
            filter_cleared = True
        if request.company is None and request.preview_hash is None and request.job is None:
            # Old records without a preview key must be checked across the full list.
            location = ConversationLocation("not_found", listing.page)
        else:
            location = actions.locate_conversation(ref, timeout_s=_remaining(deadline))
        if location.status == "unsupported_page":
            result = _result(request, "blocked", "unsupported_page")
        elif location.status == "ambiguous":
            result = _result(request, "ambiguous", "conversation_ambiguous")
        elif location.status == "not_found" and location.budget_exhausted:
            result = _result(
                request, "unverified", "budget_exhausted", exhausted=True,
            )
        elif location.status == "not_found":
            if request.company is None:
                fallback, summary, _scans, complete, exhausted = _contact_only_scan(
                    actions, request.contact_name, deadline=deadline,
                )
                ambiguous_reason = "contact_ambiguous"
                incomplete_reason = "contact_scan_incomplete"
            else:
                fallback, summary, _scans, complete, exhausted = _full_list_scan(
                    actions, lambda row: matches_conversation_ref(row, ref), deadline=deadline,
                )
                ambiguous_reason = "conversation_ambiguous"
                incomplete_reason = "conversation_scan_incomplete"
            if fallback == "ambiguous":
                result = _result(request, "ambiguous", ambiguous_reason, complete=True)
            elif fallback == "unsupported_page":
                result = _result(request, "blocked", "unsupported_page")
            elif fallback in {"filter_active", "filter_unknown"}:
                result = _result(request, "blocked", fallback)
            elif fallback == "not_found":
                result = _result(
                    request, "unverified" if not complete else "missing",
                    "budget_exhausted" if exhausted else incomplete_reason if not complete else "conversation_missing",
                    complete=complete, exhausted=exhausted,
                )
            else:
                location = ConversationLocation("found", None, summary)
                list_scan_complete = complete
                result = None
        else:
            result = None
        if result is None:
            if location.summary is not None:
                # Reposition once with the unique contact fallback identity before opening.
                ref = location.summary.ref
                location = actions.locate_conversation(ref, timeout_s=_remaining(deadline))
                if location.status != "found":
                    result = _result(request, "ambiguous", "conversation_relocated_ambiguous")
            if result is None:
                opened_by_service = True
                opened = actions.open_conversation(ref, timeout_s=_remaining(deadline))
                if opened.page is not None and opened.page.kind != PageKind.CHAT:
                    result = _result(request, "blocked", "unsupported_page")
                else:
                    result = _verify_chat(
                        actions, request, deadline=deadline, ref=ref,
                        known_outbound_keys=known_outbound_keys,
                        known_outbound_messages=known_outbound_messages,
                        pending_outgoing_text=pending_outgoing_text, restore="not_needed",
                        top_action_context=top_action_context,
                        history_scan=scan_history_for_target,
                        target_inbound_content=target_inbound_content,
                    )
        if filter_cleared:
            if defer_filter_restore and result.status == "verified":
                if list_scan_complete and not result.scan_complete:
                    result = replace(result, scan_complete=True)
                return _attach_filter_state(
                    result, restore="not_needed", cleared=True, mode=original_mode,
                )
            try:
                if opened_by_service:
                    actions.return_to("messages", timeout_s=_remaining(deadline))
            except BossActionError:
                return _result(
                    request, "blocked", "filter_restore_failed",
                    latest=result.latest_inbound_message_key,
                    outbound=result.unmatched_outbound_message_keys,
                    outbound_texts=result.unmatched_outbound_texts,
                    scope=result.read_scope, complete=result.scan_complete or list_scan_complete,
                    exhausted=result.budget_exhausted, restore="failed",
                    evidence=result.evidence_ref,
                    draft_sha256=result.input_draft_sha256,
                )
            if original_mode is None:
                restore_state = "not_restored_original_mode_unknown"
            elif _restore_filter_mode(actions, original_mode, deadline=deadline):
                restore_state = "restored"
            else:
                return _result(
                    request, "blocked", "filter_restore_failed",
                    latest=result.latest_inbound_message_key,
                    outbound=result.unmatched_outbound_message_keys,
                    outbound_texts=result.unmatched_outbound_texts,
                    scope=result.read_scope, complete=result.scan_complete or list_scan_complete,
                    exhausted=result.budget_exhausted, restore="failed",
                    evidence=result.evidence_ref,
                    draft_sha256=result.input_draft_sha256,
                )
        if list_scan_complete and not result.scan_complete:
            result = replace(result, scan_complete=True)
        return _attach_filter_state(
            result, restore=restore_state,
        )
    except BossActionError as error:
        restore_state = "not_needed"
        if filter_cleared:
            try:
                if opened_by_service:
                    actions.return_to("messages", timeout_s=_remaining(deadline))
            except BossActionError:
                return _result(request, "blocked", "filter_restore_failed", restore="failed")
            if original_mode is None:
                restore_state = "not_restored_original_mode_unknown"
            elif _restore_filter_mode(actions, original_mode, deadline=deadline):
                restore_state = "restored"
            else:
                return _result(request, "blocked", "filter_restore_failed", restore="failed")
        return _result(
            request, "blocked", error.reason,
            restore=restore_state,
        )


__all__ = [
    "InboxVerifyInput", "InboxVerifyResult", "KnownOutboundMessage", "KnownTopAction",
    "TopActionContext", "known_outbound_from_rows", "run_inbox_verify",
    "top_action_context_from_record",
]
