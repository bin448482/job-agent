"""只读核对 Inbox 待办对应的 BOSS 会话、消息新鲜度与未记录出站。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import time
from typing import Literal, cast

from actions.boss import BossActions
from actions.boss.messages import (
    ConversationRef, ConversationSummary, ConversationView, MessageDirection,
    matches_conversation_ref,
)
from actions.boss.types import BossActionError, ConversationLocation, ListPage, PageKind
from workflows.boss.unread_capture import (
    _analyze_snapshot, _business_signature, _message_key, _message_namespace,
    _target_message_key, outbound_message_key_for_view,
)


@dataclass(frozen=True)
class InboxVerifyInput:
    """保存调用方选定的待办与会话身份快照，不在设备核对中查询数据库。"""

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
        if type(self.followup_id) is not int or self.followup_id < 1:
            raise ValueError("inbox_verify_followup_id_invalid")
        if self.company is not None and not isinstance(self.company, str):
            raise ValueError("inbox_verify_company_invalid")
        if self.preview_hash is not None and not isinstance(self.preview_hash, str):
            raise ValueError("inbox_verify_preview_hash_invalid")
        if self.job is not None and not isinstance(self.job, str):
            raise ValueError("inbox_verify_job_invalid")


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
    filter_restore: Literal["restored", "failed", "not_needed"]
    evidence_ref: str | None


# 真机 XML 从不携带 at_bottom 类尾部标记，故尾部可见须用下滚签名不变的行为证据补足。
_TAIL_PROOF_SCROLL_LIMIT = 6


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
) -> InboxVerifyResult:
    """按 T0 合同组装结果，避免将设备动作结果改写为业务记录状态。"""

    return InboxVerifyResult(
        status=status, reason_code=reason, conversation_key=request.conversation_key,
        target_message_key=request.message_key, latest_inbound_message_key=latest,
        unmatched_outbound_message_keys=list(outbound or ()),
        unmatched_outbound_texts=list(outbound_texts or ()), read_scope=scope,
        scan_complete=complete, budget_exhausted=exhausted,
        filter_restore=cast(Literal["restored", "failed", "not_needed"], restore),
        evidence_ref=evidence,
    )


def _verify_chat(
    actions: BossActions,
    request: InboxVerifyInput,
    *,
    deadline: float,
    ref: ConversationRef,
    known_outbound_keys: frozenset[str],
    pending_outgoing_text: str | None,
    restore: str,
) -> InboxVerifyResult:
    """核对当前聊天的最新入站和目标入站之后的未记录人工出站。"""

    located = actions.locate_message(timeout_s=_remaining(deadline), ref=ref)
    if located.status != "found":
        if located.status in {"identity_mismatch", "identity_unavailable"}:
            return _result(request, "blocked", located.status, restore=restore)
        return _result(request, "blocked", "unsupported_page", restore=restore)
    view = actions.read_conversation(timeout_s=_remaining(deadline), expected_ref=ref)
    latest = _target_message_key(
        list(view.messages), ref=ref, conversation_key=request.conversation_key,
        history_start=view.history_start_visible,
    )
    tail_proved = view.latest_tail_visible is True
    if latest is not None and latest == request.message_key and not tail_proved:
        # 真机 XML 无尾部标记：以下滚签名不变补足尾部证据，再以沉降视图复核目标。
        settled, tail_proved = _prove_latest_tail(actions, view, deadline=deadline, ref=ref)
        if not tail_proved:
            return _result(
                request, "unverified", "latest_tail_not_visible", latest=latest,
                scope=view.read_scope, restore=restore, evidence=view.context_ref,
            )
        view = settled
        latest = _target_message_key(
            list(view.messages), ref=ref, conversation_key=request.conversation_key,
            history_start=view.history_start_visible,
        )
    if latest is None:
        return _result(
            request, "unverified", "target_message_unavailable", latest=None,
            scope=view.read_scope, restore=restore, evidence=view.context_ref,
        )
    if latest != request.message_key:
        _, _, _inbound_indexes, inbound_identities = _analyze_snapshot(
            list(view.messages), history_start=view.history_start_visible,
            conversation_key=request.conversation_key,
        )
        namespace = _message_namespace(ref, request.conversation_key)
        visible_keys = {
            _message_key(namespace, identity)
            for identity in inbound_identities
        }
        if request.message_key not in visible_keys:
            return _result(
                request, "unverified", "target_message_not_visible", latest=latest,
                scope=view.read_scope, restore=restore, evidence=view.context_ref,
            )
        return _result(
            request, "superseded", "newer_inbound", latest=latest,
            scope=view.read_scope, restore=restore, evidence=view.context_ref,
        )
    if not tail_proved:
        return _result(
            request, "unverified", "latest_tail_not_visible", latest=latest,
            scope=view.read_scope, restore=restore, evidence=view.context_ref,
        )
    target_index = max(
        (index for index, message in enumerate(view.messages)
         if message.direction == MessageDirection.INBOUND and message.content),
        default=-1,
    )
    # The target is the latest inbound; only text messages after it can prove a reply.
    unmatched: list[str] = []
    unmatched_texts: list[str] = []
    for index in range(target_index + 1, len(view.messages)):
        message = view.messages[index]
        if message.direction != MessageDirection.OUTBOUND or not message.content:
            continue
        key = outbound_message_key_for_view(
            ref, request.conversation_key, view.messages, index,
        )
        if key in known_outbound_keys:
            continue
        if key is None:
            return _result(
                request, "unverified", "outbound_identity_unavailable", latest=latest,
                scope=view.read_scope, restore=restore, evidence=view.context_ref,
            )
        if pending_outgoing_text is not None and message.content.strip() == pending_outgoing_text.strip():
            continue
        if message.type.value == "text":
            unmatched.append(key)
            unmatched_texts.append(message.content.strip())
    if unmatched:
        return _result(
            request, "verified", "answered_external", latest=latest, outbound=unmatched,
            outbound_texts=unmatched_texts,
            scope=view.read_scope, restore=restore, evidence=view.context_ref,
        )
    return _result(
        request, "verified", None, latest=latest, scope=view.read_scope,
        restore=restore, evidence=view.context_ref,
    )


def run_inbox_verify(
    request: InboxVerifyInput,
    *,
    actions: BossActions,
    timeout_s: float = 90.0,
    known_outbound_keys: frozenset[str] = frozenset(),
    pending_outgoing_text: str | None = None,
) -> InboxVerifyResult:
    """只读核对单条 Inbox 待办；不写库、不发送，动作均限定在绑定 serial。"""

    if not isinstance(request, InboxVerifyInput):
        raise ValueError("inbox_verify_input_invalid")
    if type(timeout_s) not in (int, float) or timeout_s <= 0:
        raise ValueError("inbox_verify_timeout_invalid")
    if not isinstance(known_outbound_keys, frozenset) or any(
        not isinstance(key, str) or not key for key in known_outbound_keys
    ):
        raise ValueError("inbox_verify_outbound_keys_invalid")
    if pending_outgoing_text is not None and not isinstance(pending_outgoing_text, str):
        raise ValueError("inbox_verify_pending_text_invalid")
    if getattr(actions.device, "serial", None) != request.serial:
        raise ValueError("inbox_verify_serial_mismatch")
    deadline = time.monotonic() + float(timeout_s)
    ref = ConversationRef(
        message_id=request.preview_hash, contact=request.contact_name,
        company=request.company, job=request.job,
    )
    original_filter: bool | None = None
    changed_filter = False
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
                    pending_outgoing_text=pending_outgoing_text, restore="not_needed",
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
            changed_filter = True
            applied = actions.set_conversation_filter("all", timeout_s=_remaining(deadline))
            if applied.filter_active is not False:
                try:
                    actions.restore_conversation_filter(
                        original_active=True, timeout_s=_remaining(deadline),
                    )
                except BossActionError:
                    return _result(request, "blocked", "filter_restore_failed", restore="failed")
                return _result(
                    request, "blocked", "filter_clear_unconfirmed", restore="restored",
                )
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
        elif location.status == "not_found" and request.company is None:
            fallback, summary, scans, complete, exhausted = _contact_only_scan(
                actions, request.contact_name, deadline=deadline,
            )
            if fallback == "ambiguous":
                result = _result(request, "ambiguous", "contact_ambiguous", complete=True)
            elif fallback == "unsupported_page":
                result = _result(request, "blocked", "unsupported_page")
            elif fallback in {"filter_active", "filter_unknown"}:
                result = _result(request, "blocked", fallback)
            elif fallback == "not_found":
                result = _result(
                    request, "unverified" if not complete else "missing",
                    "budget_exhausted" if exhausted else "contact_scan_incomplete" if not complete else "conversation_missing",
                    complete=complete, exhausted=exhausted,
                )
            else:
                location = ConversationLocation("found", None, summary)
                list_scan_complete = complete
                result = None
        elif location.status == "not_found":
            fallback, summary, _scans, complete, exhausted = _full_list_scan(
                actions, lambda row: matches_conversation_ref(row, ref), deadline=deadline,
            )
            if fallback == "ambiguous":
                result = _result(request, "ambiguous", "conversation_ambiguous", complete=True)
            elif fallback == "unsupported_page":
                result = _result(request, "blocked", "unsupported_page")
            elif fallback in {"filter_active", "filter_unknown"}:
                result = _result(request, "blocked", fallback)
            elif fallback == "not_found":
                result = _result(
                    request, "unverified" if not complete else "missing",
                    "budget_exhausted" if exhausted else "conversation_scan_incomplete" if not complete else "conversation_missing",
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
                        pending_outgoing_text=pending_outgoing_text, restore="not_needed",
                    )
        if changed_filter:
            try:
                if opened_by_service:
                    actions.return_to("messages", timeout_s=_remaining(deadline))
                actions.restore_conversation_filter(
                    original_active=bool(original_filter), timeout_s=_remaining(deadline),
                )
                restore_state = "restored"
            except BossActionError:
                restore_state = "failed"
                return _result(
                    request, "blocked", "filter_restore_failed",
                    latest=result.latest_inbound_message_key,
                    outbound=result.unmatched_outbound_message_keys,
                    outbound_texts=result.unmatched_outbound_texts,
                    scope=result.read_scope, complete=result.scan_complete or list_scan_complete,
                    exhausted=result.budget_exhausted, restore="failed",
                    evidence=result.evidence_ref,
                )
        return _result(
            request, result.status, result.reason_code,
            latest=result.latest_inbound_message_key,
            outbound=result.unmatched_outbound_message_keys,
            outbound_texts=result.unmatched_outbound_texts,
            scope=result.read_scope, complete=result.scan_complete or list_scan_complete,
            exhausted=result.budget_exhausted, restore=restore_state,
            evidence=result.evidence_ref,
        )
    except BossActionError as error:
        restore_state = "not_needed"
        if changed_filter:
            restore_state = "failed"
            try:
                if opened_by_service:
                    actions.return_to("messages", timeout_s=_remaining(deadline))
                actions.restore_conversation_filter(
                    original_active=bool(original_filter), timeout_s=_remaining(deadline),
                )
                restore_state = "restored"
            except BossActionError:
                return _result(request, "blocked", "filter_restore_failed", restore="failed")
        return _result(
            request, "blocked", error.reason,
            restore=restore_state,
        )


__all__ = ["InboxVerifyInput", "InboxVerifyResult", "run_inbox_verify"]
