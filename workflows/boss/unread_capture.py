"""采集单个未读 HR 会话；先登记本次观察，再独立保存完整可读聊天快照。"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Callable

from actions.boss import BossActions, BossActionError, PageKind
from actions.boss.messages import (
    ConversationKind,
    ConversationRef,
    ConversationSummary,
    ConversationView,
    Message,
    MessageDirection,
    MessageType,
)
from workflows import records
from workflows.context import RunContext

if TYPE_CHECKING:
    from .unread_recovery import UnreadRecovery


def _timeout(ctx: RunContext) -> float:
    """每次设备操作都共享本轮剩余时间。"""

    remaining = min(ctx.remaining_seconds(), ctx.timeout_s)
    if remaining <= 0:
        raise records.RecordError("capture_budget_exhausted")
    return remaining


def _call_with_recovery(
    run: Callable[[], Any],
    *,
    ctx: RunContext,
    actions: BossActions,
    ref: ConversationRef,
    expected_page: PageKind,
    recovery: UnreadRecovery | None,
    stage: str,
) -> Any:
    """业务读取遇到确认弹窗时先有界恢复，再只读当前页面继续原步骤。"""

    try:
        return run()
    except BossActionError as error:
        if recovery is None or error.page is None or error.page.kind != PageKind.DIALOG:
            raise
        outcome = recovery.recover(
            expected_page=expected_page,
            target=ref,
            stage=stage,
            reason=error.reason,
        )
        if not outcome.recovered or outcome.page is None or outcome.page.kind != expected_page:
            raise records.RecordError(
                outcome.reason or "recovery_target_unconfirmed"
            ) from error
        if expected_page == PageKind.CHAT:
            return actions.read_conversation(
                expected_ref=ref, timeout_s=_timeout(ctx)
            )
        return run()


def _capture_key(observation_key: str) -> str:
    """由本次 observation 派生唯一 capture key，使恢复写入保持幂等。"""

    digest = hashlib.sha256(observation_key.encode("utf-8")).hexdigest()
    return f"boss:capture:{digest}"


def _ref_payload(ref: ConversationRef) -> dict:
    """保存列表行可复核字段，不把候选内容或坐标当作稳定身份。"""

    return {
        "stable_id": ref.stable_id,
        "contact": ref.contact,
        "company": ref.company,
        "job": ref.job,
        "locator": ref.locator,
        "identity_ambiguous": ref.identity_ambiguous,
    }


def _signature(message: Message) -> tuple:
    """按顺序对齐视口；坐标和单屏序号不属于消息身份。"""

    return (
        message.message_id,
        message.direction.value,
        message.type.value,
        message.content,
        message.timestamp_text,
    )


def _fold(value: str | None) -> str | None:
    """折叠观察字段的空白和大小写，仅用于快照消息键命名空间。"""

    return " ".join(value.casefold().split()) if isinstance(value, str) and value.strip() else None


def _message_namespace(ref: ConversationRef, conversation_key: str | None) -> object:
    """稳定会话优先用平台 ID；否则用本次观察字段隔离不同聊天。"""

    if conversation_key and conversation_key.startswith("boss:id:"):
        return conversation_key
    return ("observed", _fold(ref.contact), _fold(ref.company), _fold(ref.job))


def _message_key(namespace: object, identity: tuple) -> str:
    """把平台消息 ID 或有证据支持的相对锚点转换为稳定消息键。"""

    payload = json.dumps((namespace, identity), ensure_ascii=False)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return f"boss:unread:{digest}"


def _merge_older(
    messages: list[Message],
    older: ConversationView,
) -> tuple[list[Message] | None, str | None]:
    """只合并有唯一有序重叠的旧视口，不把无进展或反向视口拼进历史。"""

    before = [_signature(message) for message in older.messages]
    after = [_signature(message) for message in messages]
    overlaps = [
        count for count in range(1, min(len(before), len(after)) + 1)
        if before[-count:] == after[:count]
    ]
    if len(overlaps) != 1:
        return None, "history_overlap_unproven"
    overlap = overlaps[0]
    if overlap == len(before) and not older.history_start_visible:
        return None, "history_overlap_unproven"
    if overlap == len(after) and len(before) > len(after):
        return None, "history_overlap_unproven"
    return list(older.messages[:-overlap]) + messages, None


def _analyze_snapshot(
    messages: list[Message],
    *,
    tail: bool,
    history_start: bool,
    conversation_key: str | None,
) -> tuple[str, str | None, list[int], list[tuple]]:
    """从完整快照判断最后有效方向；只有最新 HR 入站可作为回复目标。"""

    visible = [message for message in messages if message.direction != MessageDirection.SYSTEM]
    if not tail:
        return "needs_review", "latest_tail_unproven", [], []
    if not visible:
        return "needs_review", "no_inbound_evidence", [], []
    if visible[-1].direction == MessageDirection.OUTBOUND:
        return "already_answered", None, [], []

    boundary = max(
        (index for index, message in enumerate(messages)
         if message.direction == MessageDirection.OUTBOUND),
        default=-1,
    )
    segment = [
        index for index, message in enumerate(messages)
        if index > boundary and message.direction != MessageDirection.SYSTEM
    ]
    if not segment:
        return "needs_review", "no_inbound_evidence", [], []
    if any(
        messages[index].direction != MessageDirection.INBOUND
        or messages[index].type != MessageType.TEXT
        or not messages[index].content
        for index in segment
    ):
        return "needs_review", "unsupported_or_ambiguous_segment", segment, []

    anchor = None
    if boundary >= 0 and messages[boundary].message_id:
        anchor = "outbound:" + messages[boundary].message_id
    elif boundary < 0 and history_start:
        anchor = "history_start"
    identities: list[tuple] = []
    for offset, index in enumerate(segment):
        message = messages[index]
        if message.message_id:
            identities.append(("id", message.message_id))
        elif anchor is not None:
            identities.append(("relative", anchor, offset, _signature(message)))
        else:
            return "needs_review", "message_identity_unproven", segment, []

    ids = [message.message_id for message in messages if message.message_id]
    if len(ids) != len(set(ids)):
        return "needs_review", "duplicate_message_identity", segment, []
    if not history_start:
        return "needs_review", "history_start_unproven", segment, identities
    if not conversation_key:
        return "needs_review", "conversation_identity_unavailable", segment, identities
    return "performed", None, segment, identities


def _capture_payload(
    ctx: RunContext,
    ref: ConversationRef,
    conversation_key: str | None,
    observation_key: str,
    capture_key: str,
    decision_id: int,
    messages: list[Message],
    *,
    tail: bool,
    history_start: bool,
    missing: set[str],
    refs: list[str | None],
    result: str,
    reason: str | None,
    segment: list[int],
    keys: dict[int, str],
    complete: bool,
) -> dict:
    """构造可独立查询的按时间排序快照，并保留读取边界和消息证据键。"""

    rows = []
    for index, message in enumerate(messages):
        row = {
            "id": message.message_id,
            "direction": message.direction.value,
            "type": message.type.value,
            "content": message.content,
            "timestamp": message.timestamp_text,
        }
        if index in keys:
            row["key"] = keys[index]
        rows.append(row)
    inbound_keys = [keys[index] for index in segment if index in keys]
    target = inbound_keys[-1] if segment and len(inbound_keys) == len(segment) else None
    return {
        "capture_key": capture_key,
        "observation_key": observation_key,
        "observation_decision_id": decision_id,
        "conversation_key": conversation_key,
        "decision_id": decision_id,
        "operation_id": ctx.operation_id,
        "result": result,
        "reason": reason,
        "observed_at": ctx.now_local(),
        "source": "current_chat",
        "complete": complete,
        "scope": "full_history" if complete else "observed_viewports",
        "latest_tail_visible": tail,
        "history_start_visible": history_start,
        "missing_or_truncated": sorted(missing),
        "context_refs": [item for item in refs if item],
        "messages": rows,
        "inbound_keys": inbound_keys,
        "target_message_key": target,
        "ref": _ref_payload(ref),
    }


def _persist_partial(
    ctx: RunContext,
    ref: ConversationRef,
    conversation_key: str | None,
    observation_key: str,
    capture_key: str,
    decision_id: int,
    messages: list[Message],
    *,
    tail: bool,
    history_start: bool,
    missing: set[str],
    refs: list[str | None],
    reason: str,
) -> None:
    """设备失败或预算耗尽时先落已读范围，保留 observation 供后续恢复。"""

    capture = _capture_payload(
        ctx,
        ref,
        conversation_key,
        observation_key,
        capture_key,
        decision_id,
        messages,
        tail=tail,
        history_start=history_start,
        missing=missing,
        refs=refs,
        result="needs_review",
        reason=reason,
        segment=[],
        keys={},
        complete=False,
    )
    records.save_hr_capture(
        ctx,
        capture_key,
        observation_key=observation_key,
        observation_decision_id=decision_id,
        capture=capture,
        complete=False,
    )


def _collect(
    ctx: RunContext,
    actions: BossActions,
    ref: ConversationRef,
    conversation_key: str | None,
    observation_key: str,
    capture_key: str,
    decision_id: int,
    view: ConversationView,
    *,
    defer_completion: bool = False,
    recovery: UnreadRecovery | None = None,
    confirm: Callable[[dict], None] | None = None,
) -> dict:
    """从最新尾部向上读取到可证明起点；跨过我方出站，失败时保留已取得范围。

    ``confirm`` 在读取完成、写业务消息和完整快照之前调用，让调用方用本次实际
    采集的页面证据审核上下文；审核不通过时抛出异常，正式消息与完整快照都不落库。
    """

    seen: set[str | None] = set()
    refs: list[str | None] = []
    missing = set(view.missing_or_truncated)
    while view.latest_tail_visible is not True and view.context_ref not in seen:
        seen.add(view.context_ref)
        refs.append(view.context_ref)
        try:
            view = _call_with_recovery(
                lambda: actions.scroll_conversation(
                    "down", expected_ref=ref, timeout_s=_timeout(ctx),
                ),
                ctx=ctx,
                actions=actions,
                ref=ref,
                expected_page=PageKind.CHAT,
                recovery=recovery,
                stage="capture_scroll_tail",
            )
        except (BossActionError, records.RecordError) as error:
            _persist_partial(
                ctx, ref, conversation_key, observation_key, capture_key, decision_id,
                list(view.messages), tail=False, history_start=view.history_start_visible,
                missing=missing, refs=refs, reason=getattr(error, "reason", "capture_interrupted"),
            )
            raise

    refs.append(view.context_ref)
    tail = view.latest_tail_visible is True
    messages = list(view.messages)
    history_start = view.history_start_visible is True
    _persist_partial(
        ctx, ref, conversation_key, observation_key, capture_key, decision_id,
        messages, tail=tail, history_start=history_start, missing=missing, refs=refs,
        reason="capture_in_progress" if tail else "latest_tail_unproven",
    )

    failure = None if tail else "latest_tail_unproven"
    while failure is None and not history_start:
        try:
            older = _call_with_recovery(
                lambda: actions.scroll_conversation(
                    "up", expected_ref=ref, timeout_s=_timeout(ctx),
                ),
                ctx=ctx,
                actions=actions,
                ref=ref,
                expected_page=PageKind.CHAT,
                recovery=recovery,
                stage="capture_scroll_history",
            )
        except (BossActionError, records.RecordError) as error:
            _persist_partial(
                ctx, ref, conversation_key, observation_key, capture_key, decision_id,
                messages, tail=tail, history_start=history_start, missing=missing, refs=refs,
                reason=getattr(error, "reason", "capture_interrupted"),
            )
            raise
        if older.context_ref in seen:
            failure = "history_overlap_unproven"
            break
        seen.add(older.context_ref)
        refs.append(older.context_ref)
        merged, merge_reason = _merge_older(messages, older)
        if merge_reason is not None:
            failure = merge_reason
            break
        messages = merged
        missing.update(older.missing_or_truncated)
        history_start = older.history_start_visible is True
        view = older
        _persist_partial(
            ctx, ref, conversation_key, observation_key, capture_key, decision_id,
            messages, tail=tail, history_start=history_start, missing=missing, refs=refs,
            reason="capture_in_progress",
        )

    if failure is None and not history_start:
        failure = "history_start_unproven"

    result, reason, segment, identities = _analyze_snapshot(
        messages, tail=tail, history_start=history_start, conversation_key=conversation_key,
    )
    if result == "needs_review" and reason == "history_start_unproven" and failure:
        reason = failure
    namespace = _message_namespace(ref, conversation_key)
    keys = {
        index: _message_key(namespace, identity)
        for index, identity in zip(segment, identities)
    }
    entries: list[tuple[str, str]] = []
    if conversation_key and identities and all(
        index in keys and isinstance(messages[index].content, str) and messages[index].content
        for index in segment
    ):
        entries = [
            (keys[index], messages[index].content)
            for index in segment
        ]
    if result == "performed" and not entries:
        result, reason = "needs_review", "conversation_identity_unavailable"
    complete = bool(result != "needs_review" and reason is None and tail and history_start)
    capture = _capture_payload(
        ctx, ref, conversation_key, observation_key, capture_key, decision_id, messages,
        tail=tail, history_start=history_start, missing=missing, refs=refs,
        result=result, reason=reason, segment=segment, keys=keys, complete=complete,
    )
    if confirm is not None:
        confirm(capture)
    records.commit_hr_capture(
        ctx, decision_id, capture, entries, finalize=not defer_completion,
    )
    return capture


def _register_conversation(ctx: RunContext, ref: ConversationRef) -> str | None:
    """尽量建立消息证据所需的会话；跨次身份不明不阻止本次快照保存。"""

    try:
        return records.register_boss_hr(ctx, ref)
    except records.RecordError as error:
        if error.reason in {"conversation_identity_ambiguous", "conversation_identity_unavailable"}:
            return None
        raise


def new_capture_keys() -> tuple[str, str]:
    """为同一会话在运行中出现的第二次采集生成新的 observation/capture 键。"""

    observation_key = f"boss:observation:{uuid.uuid4().hex}"
    return observation_key, _capture_key(observation_key)


def message_key_for(ref: ConversationRef, conversation_key: str | None, message: Message) -> str | None:
    """按采集同一命名空间为单条消息派生稳定键；缺证据身份时返回 None。"""

    if not message.message_id:
        return None
    return _message_key(
        _message_namespace(ref, conversation_key), ("id", message.message_id)
    )


def capture_current_chat(
    ctx: RunContext,
    actions: BossActions,
    ref: ConversationRef,
    view: ConversationView,
    *,
    observation_key: str,
    observation_decision_id: int,
    capture_key: str,
    recovery: UnreadRecovery | None = None,
    confirm: Callable[[dict], None] | None = None,
) -> dict:
    """从当前已打开的聊天再次采集一份独立快照，不重新打开会话。"""

    conversation_key = _register_conversation(ctx, ref)
    return _collect(
        ctx,
        actions,
        ref,
        conversation_key,
        observation_key,
        capture_key,
        observation_decision_id,
        view,
        defer_completion=True,
        recovery=recovery,
        confirm=confirm,
    )


def begin_capture_unread(
    ctx: RunContext, actions: BossActions, row: ConversationSummary, *,
    recovery: UnreadRecovery | None = None,
) -> dict:
    """先登记本次观察并打开会话，返回尚未写业务消息/快照的采集上下文。"""

    if row.kind != ConversationKind.HR or row.unread is not True:
        raise records.RecordError("confirmed_unread_hr_required")
    ref = row.ref
    observation_key = f"boss:observation:{uuid.uuid4().hex}"
    capture_key = _capture_key(observation_key)
    observation = {
        "ref": _ref_payload(ref),
        "unread_evidence": row.unread_evidence,
        "kind_evidence": row.kind_evidence,
        "row_evidence": row.row_evidence,
        "unread_count": row.unread_count,
        "observation_key": observation_key,
        "capture_key": capture_key,
    }
    decision_id, key, fresh = records.save_unread_observation(
        ctx, observation, observation_key=observation_key,
    )
    if not fresh:
        raise records.RecordError("unread_observation_already_exists")
    view = _call_with_recovery(
        lambda: actions.open_conversation(ref, timeout_s=_timeout(ctx)),
        ctx=ctx,
        actions=actions,
        ref=ref,
        expected_page=PageKind.CHAT,
        recovery=recovery,
        stage="capture_open",
    )
    if not ref.stable_id:
        view = _call_with_recovery(
            lambda: actions.read_conversation(expected_ref=ref, timeout_s=_timeout(ctx)),
            ctx=ctx,
            actions=actions,
            ref=ref,
            expected_page=PageKind.CHAT,
            recovery=recovery,
            stage="capture_read",
        )
    conversation_key = _register_conversation(ctx, ref)
    return {
        "ctx": ctx,
        "ref": ref,
        "view": view,
        "conversation_key": conversation_key,
        "observation_key": key,
        "capture_key": capture_key,
        "decision_id": decision_id,
    }


def collect_capture(
    opened: dict, actions: BossActions, *,
    defer_completion: bool = False,
    recovery: UnreadRecovery | None = None,
    confirm: Callable[[dict], None] | None = None,
) -> dict:
    """审核通过后才采集并提交本次业务消息证据与快照。"""

    return _collect(
        opened["ctx"], actions, opened["ref"], opened["conversation_key"],
        opened["observation_key"], opened["capture_key"], opened["decision_id"],
        opened["view"], defer_completion=defer_completion, recovery=recovery,
        confirm=confirm,
    )


def capture_unread(
    ctx: RunContext, actions: BossActions, row: ConversationSummary, *,
    defer_completion: bool = False,
    recovery: UnreadRecovery | None = None,
    confirm: Callable[[dict], None] | None = None,
) -> dict:
    """先登记观察并打开，再采集快照；保留旧调用方的单函数入口。"""

    opened = begin_capture_unread(ctx, actions, row, recovery=recovery)
    return collect_capture(
        opened, actions, defer_completion=defer_completion, recovery=recovery,
        confirm=confirm,
    )


def begin_resume_unread(
    ctx: RunContext, actions: BossActions, decision_id: int, *,
    recovery: UnreadRecovery | None = None,
) -> dict:
    """恢复 pending 观察并打开/读取目标聊天，返回尚未写快照的上下文。"""

    pending = next((row for row in records.unresolved_unread_discoveries(ctx.connection)
                    if row['decision_id'] == decision_id and row['action_result'] == 'pending'), None)
    if pending is None:
        raise records.RecordError("pending_discovery_unavailable")
    observation = json.loads(pending['decision_value']).get('observation')
    if not observation or not observation.get('ref'):
        raise records.RecordError("pending_identity_unavailable")
    ref = ConversationRef(**observation['ref'])
    observation_key = observation.get('observation_key') or pending['observation_key']
    capture_key = observation.get('capture_key') or _capture_key(observation_key)
    owner = replace(ctx, operation_id=pending['operation_id'])
    page = actions.inspect_page(timeout_s=_timeout(owner))
    if page.kind == PageKind.DIALOG:
        if recovery is None:
            raise records.RecordError("pending_target_unavailable")
        outcome = recovery.recover(
            expected_page=PageKind.CHAT,
            target=ref,
            stage="resume_dialog",
            reason="dialog_blocks_pending_target",
        )
        if not outcome.recovered or outcome.page is None or outcome.page.kind != PageKind.CHAT:
            raise records.RecordError(outcome.reason or "recovery_target_unconfirmed")
        page = outcome.page
    if page.kind == PageKind.CHAT:
        view = _call_with_recovery(
            lambda: actions.read_conversation(expected_ref=ref, timeout_s=_timeout(owner)),
            ctx=owner,
            actions=actions,
            ref=ref,
            expected_page=PageKind.CHAT,
            recovery=recovery,
            stage="resume_read",
        )
    elif page.kind == PageKind.MESSAGES:
        view = _call_with_recovery(
            lambda: actions.open_conversation(ref, timeout_s=_timeout(owner)),
            ctx=owner,
            actions=actions,
            ref=ref,
            expected_page=PageKind.CHAT,
            recovery=recovery,
            stage="resume_open",
        )
        if not ref.stable_id:
            view = _call_with_recovery(
                lambda: actions.read_conversation(expected_ref=ref, timeout_s=_timeout(owner)),
                ctx=owner,
                actions=actions,
                ref=ref,
                expected_page=PageKind.CHAT,
                recovery=recovery,
                stage="resume_read",
            )
    else:
        raise records.RecordError("pending_target_unavailable")
    conversation_key = records.capture_conversation_key(owner.connection, capture_key)
    if conversation_key is None:
        conversation_key = _register_conversation(owner, ref)
    return {
        "ctx": owner,
        "ref": ref,
        "view": view,
        "conversation_key": conversation_key,
        "observation_key": observation_key,
        "capture_key": capture_key,
        "decision_id": decision_id,
    }


def resume_unread(
    ctx: RunContext, actions: BossActions, decision_id: int, *,
    defer_completion: bool = False,
    recovery: UnreadRecovery | None = None,
) -> dict:
    """恢复 pending 并采集；保留旧调用方的单函数入口。"""

    opened = begin_resume_unread(ctx, actions, decision_id, recovery=recovery)
    return collect_capture(
        opened, actions, defer_completion=defer_completion, recovery=recovery
    )


__all__ = [
    "begin_capture_unread",
    "begin_resume_unread",
    "capture_current_chat",
    "capture_unread",
    "collect_capture",
    "message_key_for",
    "new_capture_keys",
    "resume_unread",
]
