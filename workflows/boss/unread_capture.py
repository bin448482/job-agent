"""采集单个未读 HR 会话；先登记本次观察，再独立保存完整可读聊天快照。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Callable

from actions.boss import BossActions, BossActionError, ListPage, PageKind
from actions.boss.messages import (
    ConversationKind,
    ConversationRef,
    ConversationSummary,
    ConversationView,
    Message,
    MessageDirection,
    conversation_identity,
    matches_conversation_ref,
)
from workflows import records
from workflows.context import RunContext

if TYPE_CHECKING:
    from .unread_recovery import UnreadRecovery


# 补读历史会持续向上滚动；至少为后续发送保留足够预算，低于该值不再补读。
HISTORY_RESERVE_SECONDS = 90.0
# 最新视口业务消息数不超过该值视为短会话，无需补读历史，直接保持当前视口。
HISTORY_SHORT_VIEWPORT_LIMIT = 8
# 补读向上的硬上限：滚动次数或墙钟耗时先到者为准，超限即停止并标记 partial。
HISTORY_SCROLL_LIMIT = 6
HISTORY_SCROLL_BUDGET_SECONDS = 20.0
# 向下回到底部的硬上限：在向上滚动次数基础上保留少量确认余量；即使总预算无限
# （auto run 的 --max-seconds 0）或视口内容持续变化，也不会无限等待到底部标记。
HISTORY_RESTORE_SCROLL_SLACK = 2
# 待办恢复按身份寻找目标时的单方向列表扫描上限，避免 unlimited 预算下视口持续变化时死循环。
PENDING_SCAN_SCROLL_LIMIT = 60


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


def _read_chat_without_identity_block(
    ctx: RunContext, actions: BossActions, ref: ConversationRef, *,
    recovery: UnreadRecovery | None, stage: str,
) -> Any:
    """读取目标聊天；仅身份不可读/不一致时退回普通读取，其它错误保持原样。

    用户已确认：聊天页头部读不出或读到的联系人与公司同列表不一致时，仍按正常
    流程处理该会话，不再追加身份拦截；可能有副作用的失败仍上抛。
    """

    try:
        return _call_with_recovery(
            lambda: actions.read_conversation(expected_ref=ref, timeout_s=_timeout(ctx)),
            ctx=ctx, actions=actions, ref=ref,
            expected_page=PageKind.CHAT, recovery=recovery, stage=stage,
        )
    except BossActionError as error:
        if (error.reason not in {"identity_unavailable", "identity_mismatch"}
                or error.effect_may_have_occurred):
            raise
        return _call_with_recovery(
            lambda: actions.read_conversation(timeout_s=_timeout(ctx)),
            ctx=ctx, actions=actions, ref=ref,
            expected_page=PageKind.CHAT, recovery=recovery, stage=stage,
        )


def _capture_key(observation_key: str) -> str:
    """由本次 observation 派生唯一 capture key，使恢复写入保持幂等。"""

    digest = hashlib.sha256(observation_key.encode("utf-8")).hexdigest()
    return f"boss:capture:{digest}"


def _ref_payload(ref: ConversationRef) -> dict:
    """保存列表行可复核字段，不把候选内容或坐标当作稳定身份。"""

    return {
        "message_id": ref.message_id,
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


def _message_namespace(ref: ConversationRef, conversation_key: str | None) -> object:
    """用统一会话键隔离消息，不再把职位或 XML 平台 ID 当作会话身份。"""

    if conversation_key:
        return conversation_key
    return conversation_identity(ref)


def _message_key(namespace: object, identity: tuple) -> str:
    """把平台消息 ID 或有证据支持的相对锚点转换为稳定消息键。"""

    payload = json.dumps((namespace, identity), ensure_ascii=False)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return f"boss:unread:{digest}"


def _analyze_snapshot(
    messages: list[Message], *, history_start: bool, conversation_key: str | None,
) -> tuple[str, str | None, list[int], list[tuple]]:
    """为可见 HR 入站建立证据键；回复与否由模型结合前后双方消息判断。"""

    if not conversation_key:
        return "needs_review", "conversation_identity_unavailable", [], []
    ids = [message.message_id for message in messages if message.message_id]
    if len(ids) != len(set(ids)):
        return "needs_review", "duplicate_message_identity", [], []
    segment, identities = [], []
    anchor = "history_start" if history_start else None
    offset = 0
    occurrences = {}
    for index, message in enumerate(messages):
        if message.direction == MessageDirection.OUTBOUND:
            anchor = "outbound:" + message.message_id if message.message_id else None
            offset = 0
        elif message.direction == MessageDirection.INBOUND and message.content:
            signature = _signature(message)
            occurrence = occurrences.get(signature, 0)
            occurrences[signature] = occurrence + 1
            if message.message_id:
                identity = ("id", message.message_id)
            elif anchor:
                identity = ("relative", anchor, offset, signature)
            else:
                identity = ("observed", signature, occurrence)
            segment.append(index)
            identities.append(identity)
            offset += 1
    if not segment:
        return "needs_review", "no_inbound_evidence", [], []
    return "performed", None, segment, identities


def _stable_message_key(message: Message) -> tuple:
    """为跨视口去重生成稳定键：优先平台消息 ID，缺失时用可见内容与时间。"""

    if message.message_id:
        return ("id", message.message_id)
    return (
        "observed",
        message.direction.value,
        message.type.value,
        message.content or "",
        message.timestamp_text or "",
    )


def _business_signature(messages: list[Message] | tuple[Message, ...]) -> tuple[tuple, ...]:
    """把一屏业务消息压缩为有序稳定键，忽略平台系统提示行；仅用于判断视图是否仍在移动。"""

    return tuple(
        _stable_message_key(message)
        for message in messages
        if message.direction != MessageDirection.SYSTEM
    )


def _latest_business_key(messages: list[Message] | tuple[Message, ...]) -> tuple | None:
    """返回一屏中最后一条非系统消息的稳定键；全为系统行或空屏时返回 None。"""

    for message in reversed(messages):
        if message.direction != MessageDirection.SYSTEM:
            return _stable_message_key(message)
    return None


def _target_message_key(
    messages: list[Message],
    *,
    ref: ConversationRef,
    conversation_key: str | None,
    history_start: bool,
) -> str | None:
    """按采集同一规则计算最新视口的目标入站键；用于补读后核对目标仍在底部。"""

    if not conversation_key:
        return None
    result, _, segment, identities = _analyze_snapshot(
        messages, history_start=history_start, conversation_key=conversation_key,
    )
    if result != "performed" or not segment:
        return None
    return _message_key(_message_namespace(ref, conversation_key), identities[-1])


def _has_inbound_text(view: ConversationView) -> bool:
    """判断当前视口是否包含至少一条带正文的 HR 入站。"""

    return any(
        message.direction == MessageDirection.INBOUND and message.content
        for message in view.messages
    )


def find_latest_inbound_view(
    ctx: RunContext,
    actions: BossActions,
    ref: ConversationRef,
    view: ConversationView,
) -> ConversationView:
    """从当前视口向上有界滚动，返回第一个包含 HR 文本入站的视口。

    目标模式只关心“最新可回复的 HR 入站”；当前视口没有入站时向上滚动，
    遇到第一个含入站的视口即停止，不继续到顶部，也不回到底部，避免无 ID
    入站的视口锚点键在回滚后漂移。预算/滚动上限或明确顶部仍无入站时
    抛 ``latest_inbound_unavailable``，由上层暂停且不发送。
    """

    if _has_inbound_text(view):
        return view
    deadline = time.monotonic() + HISTORY_SCROLL_BUDGET_SECONDS
    last_signature = _business_signature(view.messages)
    for _ in range(HISTORY_SCROLL_LIMIT):
        if ctx.remaining_seconds() < HISTORY_RESERVE_SECONDS:
            break
        if time.monotonic() >= deadline:
            break
        viewport = actions.scroll_conversation(
            "up", timeout_s=_timeout(ctx), expected_ref=ref,
        )
        if _has_inbound_text(viewport):
            return viewport
        signature = _business_signature(viewport.messages)
        if viewport.history_start_visible is True or signature == last_signature:
            break
        last_signature = signature
    raise records.RecordError("latest_inbound_unavailable")


def collect_conversation_history(
    ctx: RunContext,
    actions: BossActions,
    ref: ConversationRef,
    view: ConversationView,
    *,
    conversation_key: str | None,
) -> dict:
    """打开会话并保存当前视口后只读向上补读 JD 历史，再回到底部。

    最新视口业务消息数不超过 ``HISTORY_SHORT_VIEWPORT_LIMIT`` 时视为短会话，
    直接按空历史处理、不滚动、不移动视口。否则向上滚动按稳定消息键去重合并，
    保持从旧到新；某次滚动后的业务视图签名与上一次完全相同时立即判定已到顶部
    并停止（不再多试探一次），明确看到会话顶部也停止。向上补读受
    ``HISTORY_SCROLL_LIMIT`` 次或 ``HISTORY_SCROLL_BUDGET_SECONDS`` 秒硬上限约束，
    先到者为准，超限即停止并标记 ``partial``。随后向下滚回底部，某次向下滚动后
    视图不变或明确看到最新尾部即停。平台系统提示行不参与移动或一致性判断，也不
    进入合并历史。重新读取最新视口后，只要求最新一条业务消息未变、本次目标入站
    仍在，否则抛 ``history_restore_unconfirmed`` 暂停，不在错误页面决策或发送；
    不比较整屏消息集合。向上滚动失败保留已收集历史继续回到底部；剩余预算不足以
    完成后续发送时直接跳过补读，完全不移动当前视口。
    """

    baseline = list(view.messages)
    baseline_business = _business_signature(baseline)
    merged = [
        message for message in baseline if message.direction != MessageDirection.SYSTEM
    ]
    seen = {_stable_message_key(message) for message in merged}
    reached_top = view.history_start_visible is True
    partial = False
    skipped = False
    skip_reason: str | None = None
    scrolled = False
    last_signature = baseline_business

    if not reached_top:
        if len(baseline_business) <= HISTORY_SHORT_VIEWPORT_LIMIT:
            # 短会话整屏即可覆盖，无需补读；保持当前视口不动。
            skipped = True
            skip_reason = "history_skipped_short_viewport"
        elif ctx.remaining_seconds() < HISTORY_RESERVE_SECONDS:
            # 预算不足以保证补读后仍能完成发送：保持原视口，不冒险滚动。
            skipped = True
            skip_reason = "history_budget_skipped"
        else:
            backfill_deadline = time.monotonic() + HISTORY_SCROLL_BUDGET_SECONDS
            up_scrolls = 0
            try:
                while True:
                    if ctx.remaining_seconds() < HISTORY_RESERVE_SECONDS:
                        break
                    if (
                        up_scrolls >= HISTORY_SCROLL_LIMIT
                        or time.monotonic() >= backfill_deadline
                    ):
                        # 持续变化触碰硬上限：放弃继续补读，但保留已收集历史。
                        partial = True
                        break
                    scrolled = True
                    up_scrolls += 1
                    viewport = actions.scroll_conversation(
                        "up", timeout_s=_timeout(ctx), expected_ref=ref,
                    )
                    signature = _business_signature(viewport.messages)
                    unchanged = signature == last_signature
                    last_signature = signature
                    older: list[Message] = []
                    for message in viewport.messages:
                        if message.direction == MessageDirection.SYSTEM:
                            continue
                        key = _stable_message_key(message)
                        if key in seen:
                            continue
                        seen.add(key)
                        older.append(message)
                    merged = older + merged
                    if viewport.history_start_visible is True:
                        reached_top = True
                        break
                    if unchanged:
                        # 与上一屏完全相同：已在顶部或无法继续上移，立即停止。
                        break
            except BossActionError:
                # 向上滚动失败只损失补读范围；仍需尝试回到底部并核对最新视口。
                partial = True

    if scrolled:
        try:
            restore_limit = up_scrolls + HISTORY_RESTORE_SCROLL_SLACK
            restore_scrolls = 0
            while True:
                if ctx.remaining_seconds() <= 0:
                    raise records.RecordError("history_restore_unconfirmed")
                if restore_scrolls >= restore_limit:
                    # 向下回位超过向上次数余量仍未证明到底/尾部不变：视为回位未确认，
                    # 不把持续变化视口的无限等待当成正常滚动。
                    raise records.RecordError("history_restore_unconfirmed")
                restore_scrolls += 1
                viewport = actions.scroll_conversation(
                    "down", timeout_s=_timeout(ctx), expected_ref=ref,
                )
                signature = _business_signature(viewport.messages)
                unchanged = signature == last_signature
                last_signature = signature
                if viewport.latest_tail_visible is True:
                    break
                if unchanged:
                    # 与上一屏完全相同（两屏连续相同）：已回到底部，立即停止。
                    break
            fresh = actions.read_conversation(
                expected_ref=ref, timeout_s=_timeout(ctx),
            )
        except BossActionError as error:
            raise records.RecordError("history_restore_unconfirmed") from error
        if _latest_business_key(fresh.messages) != _latest_business_key(baseline):
            raise records.RecordError("history_restore_unconfirmed")
        history_start = view.history_start_visible is True or reached_top
        target_key = _target_message_key(
            baseline, ref=ref, conversation_key=conversation_key,
            history_start=history_start,
        )
        fresh_target = _target_message_key(
            list(fresh.messages), ref=ref, conversation_key=conversation_key,
            history_start=history_start,
        )
        if target_key is not None and fresh_target != target_key:
            raise records.RecordError("history_restore_unconfirmed")

    return {
        "messages": tuple(merged),
        "reached_top": reached_top,
        "partial": partial,
        "skipped": skipped,
        "skip_reason": skip_reason,
    }


def _history_messages(current: list[Message], history: dict) -> list[Message]:
    """从补读结果中取早于最新视口的消息，按稳定键排除当前视口消息。"""

    current_keys = {_stable_message_key(message) for message in current}
    merged = history.get("messages") if isinstance(history, dict) else None
    if not isinstance(merged, (list, tuple)):
        return []
    return [
        message for message in merged
        if isinstance(message, Message)
        and _stable_message_key(message) not in current_keys
    ]


def _capture_payload(
    ctx: RunContext,
    ref: ConversationRef,
    conversation_key: str | None,
    observation_key: str,
    capture_key: str,
    decision_id: int,
    messages: list[Message],
    *,
    tail: bool | None,
    history_start: bool,
    missing: set[str],
    refs: list[str | None],
    result: str,
    reason: str | None,
    segment: list[int],
    keys: dict[int, str],
    complete: bool,
    history: list[Message] | None = None,
    history_meta: dict | None = None,
) -> dict:
    """构造可独立查询的按时间排序快照，并保留读取边界和消息证据键。

    ``messages`` 只承载最新视口并决定正式消息证据；补读到的更早消息单独保存在
    ``history_messages``，只供快照审计和语义判断上下文，不参与 ``inbound_keys``、
    ``target_message_key`` 或 ``hr_messages`` 的写入范围。
    """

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
    history_rows = [
        {
            "id": message.message_id,
            "direction": message.direction.value,
            "type": message.type.value,
            "content": message.content,
            "timestamp": message.timestamp_text,
        }
        for message in (history or [])
    ]
    if history_rows:
        scope = "current_viewport_plus_history"
    else:
        scope = "full_history" if complete else "current_viewport"
    meta = history_meta or {}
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
        "scope": scope,
        "latest_tail_visible": tail,
        "history_start_visible": history_start,
        "history_reached_top": bool(meta.get("reached_top")),
        "history_partial": bool(meta.get("partial")),
        "history_budget_skipped": meta.get("skip_reason") == "history_budget_skipped",
        "history_skipped_short_viewport": (
            meta.get("skip_reason") == "history_skipped_short_viewport"
        ),
        "history_message_count": len(history_rows),
        "missing_or_truncated": sorted(missing),
        "context_refs": [item for item in refs if item],
        "messages": rows,
        "history_messages": history_rows,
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
    tail: bool | None,
    history_start: bool,
    missing: set[str],
    refs: list[str | None],
    reason: str,
    history: list[Message] | None = None,
    history_meta: dict | None = None,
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
        history=history,
        history_meta=history_meta,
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
    commit: bool = True,
) -> dict:
    """构造当前可读消息及真实读取范围的快照；commit 关闭时只保留部分快照。

    正式消息与完整快照的提交可延后到只读审核之后的串行节点；关闭 commit 时
    仍按现状先落部分快照，供中断恢复使用。
    """

    prepared = prepare_capture({
        "ctx": ctx,
        "ref": ref,
        "conversation_key": conversation_key,
        "observation_key": observation_key,
        "capture_key": capture_key,
        "decision_id": decision_id,
        "view": view,
    })
    capture = prepared["capture"]
    entries = prepared["entries"]
    if confirm is not None:
        confirm(capture)
    if commit:
        records.commit_hr_capture(
            ctx, decision_id, capture, entries, finalize=not defer_completion,
        )
    return capture


def prepare_capture(opened: dict) -> dict:
    """构造完整采集上下文并先落部分快照，但不提交正式消息与完整快照。

    只读审核与 HR 判断可在提交前完成；正式写入由串行持久化节点调用
    ``commit_capture`` 执行。返回的 capture 含聊天正文，只能留在本进程内存，
    不得写入图状态或检查点。
    """

    view = opened["view"]
    messages = list(view.messages)
    history_meta = opened.get("history") if isinstance(opened.get("history"), dict) else {}
    history_messages = _history_messages(messages, history_meta)
    tail = view.latest_tail_visible
    history_start = (
        view.history_start_visible is True or history_meta.get("reached_top") is True
    )
    refs = [view.context_ref]
    missing = set(view.missing_or_truncated)
    ctx = opened["ctx"]
    ref = opened["ref"]
    conversation_key = opened["conversation_key"]
    observation_key = opened["observation_key"]
    capture_key = opened["capture_key"]
    decision_id = opened["decision_id"]
    _persist_partial(
        ctx, ref, conversation_key, observation_key, capture_key, decision_id,
        messages, tail=tail, history_start=history_start, missing=missing, refs=refs,
        reason="capture_in_progress", history=history_messages, history_meta=history_meta,
    )
    result, reason, segment, identities = _analyze_snapshot(
        messages, history_start=history_start, conversation_key=conversation_key,
    )
    namespace = _message_namespace(ref, conversation_key)
    keys = {
        index: _message_key(namespace, identity)
        for index, identity in zip(segment, identities)
    }
    entries: list[dict[str, str]] = []
    if conversation_key and identities and all(
        index in keys and isinstance(messages[index].content, str) and messages[index].content
        for index in segment
    ):
        outbound_occurrences: dict[tuple, int] = {}
        for index, message in enumerate(messages):
            if index in keys:
                key, direction, message_type = keys[index], "inbound", "text"
            elif (message.direction == MessageDirection.OUTBOUND
                  and isinstance(message.content, str) and message.content):
                identity = _stable_message_key(message)
                occurrence = outbound_occurrences.get(identity, 0)
                outbound_occurrences[identity] = occurrence + 1
                # 无平台 ID 的同字段出站须区分视口内出现次数，重放时仍得到同一键。
                identity = identity if message.message_id else (*identity, occurrence)
                key = _message_key(namespace, ("outbound", *identity))
                direction, message_type = "outbound", message.type.value
            else:
                continue
            entries.append({
                "message_key": key, "content": message.content,
                "direction": direction, "message_type": message_type,
            })
    if result == "performed" and not entries:
        result, reason = "needs_review", "conversation_identity_unavailable"
    complete = bool(result != "needs_review" and reason is None and tail and history_start)
    capture = _capture_payload(
        ctx, ref, conversation_key, observation_key, capture_key, decision_id, messages,
        tail=tail, history_start=history_start, missing=missing, refs=refs,
        result=result, reason=reason, segment=segment, keys=keys, complete=complete,
        history=history_messages, history_meta=history_meta,
    )
    return {"capture": capture, "entries": entries}


def commit_capture(
    ctx: RunContext, decision_id: int, capture: dict, entries: list[dict[str, str]],
    *, finalize: bool = False,
) -> None:
    """串行提交最新视口双方消息与完整快照；validated 审核后的唯一写入入口。"""

    records.commit_hr_capture(ctx, decision_id, capture, entries, finalize=finalize)


def _register_conversation(
    ctx: RunContext, ref: ConversationRef, conversation_key: str | None = None,
) -> str | None:
    """尽量建立消息证据所需的会话；跨次身份不明不阻止本次快照保存。

    传入 ``conversation_key`` 时沿用已保存键，保证当前采集与续接沿用同一会话。
    """

    try:
        return records.register_boss_hr(ctx, ref, conversation_key=conversation_key)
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


def outbound_message_key_for_view(
    ref: ConversationRef, conversation_key: str | None, messages, index: int,
) -> str | None:
    """按采集同一算法为视口内指定出站派生稳定键；无平台 ID 时用稳定签名加出现次数。

    采集落库键以 ("outbound", 稳定身份[, 出现次数]) 派生（见 _collect 出站分支），
    Inbox 核验/回复证据须用同一键才能与库内出站对齐；非出站索引返回 None。
    """

    message = messages[index]
    if message.direction != MessageDirection.OUTBOUND:
        return None
    identity = _stable_message_key(message)
    if not message.message_id:
        occurrence = sum(
            1 for prior in messages[:index]
            if prior.direction == MessageDirection.OUTBOUND
            and _stable_message_key(prior) == identity
        )
        identity = (*identity, occurrence)
    return _message_key(_message_namespace(ref, conversation_key), ("outbound", *identity))


def capture_current_chat(
    ctx: RunContext,
    actions: BossActions,
    ref: ConversationRef,
    view: ConversationView,
    *,
    observation_key: str,
    observation_decision_id: int,
    capture_key: str,
    conversation_key: str | None = None,
    recovery: UnreadRecovery | None = None,
    confirm: Callable[[dict], None] | None = None,
) -> dict:
    """从当前已打开的聊天再次采集一份独立快照，不重新打开会话。

    传入 ``conversation_key``（通常取自图状态中已保存的键）时沿用该会话，
    不因发送后列表预览变化而改换当前会话。
    """

    conversation_key = _register_conversation(ctx, ref, conversation_key)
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
    allow_read: bool = False,
    include_history: bool = True,
    target_latest_inbound: bool = False,
    listing: ListPage | None = None,
) -> dict:
    """登记并采集目标会话；目标模式先核对当前聊天，必要时从列表重开。

    ``listing`` 为扫描阶段已核对并带截图的列表视口；从列表打开会话时透传给
    ``open_conversation``，让动作层复用行位置、跳过整页重读。缺失或失效时动作层
    自行完整读取。打开会话返回的已解析视口同样被复用，避免随即再次读取聊天页。
    """

    if row.kind != ConversationKind.HR or (not allow_read and row.unread is not True):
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
    view = None
    if allow_read:
        page = actions.inspect_page(timeout_s=_timeout(ctx))
        if page.kind == PageKind.CHAT:
            try:
                view = _read_chat_without_identity_block(
                    ctx, actions, ref, recovery=recovery, stage="capture_read",
                )
            except BossActionError as error:
                if error.effect_may_have_occurred or error.reason not in {
                    "identity_mismatch", "identity_unavailable",
                    "unsupported_page", "invalid_page",
                }:
                    raise
                actions.return_to("messages", timeout_s=_timeout(ctx))
        elif page.kind in {PageKind.HOME, PageKind.JOBS, PageKind.JOB_DETAIL}:
            # BOSS 从后台恢复可能停在首页/职位等非列表页；先导航到消息列表再打开目标。
            page = actions.open_messages(timeout_s=_timeout(ctx))
            if page.kind != PageKind.MESSAGES:
                raise records.RecordError("messages_navigation_unconfirmed")
    if view is None:
        opened_view = _call_with_recovery(
            lambda: actions.open_conversation(
                ref, timeout_s=_timeout(ctx),
                **({"listing": listing} if isinstance(listing, ListPage) else {}),
            ),
            ctx=ctx,
            actions=actions,
            ref=ref,
            expected_page=PageKind.CHAT,
            recovery=recovery,
            stage="capture_open",
        )
        # 打开会话时动作已解析并核验当前聊天视口；直接复用它，避免紧接着再读一次。
        # 拿到的不是有效视口（旧替身/异常返回）时才回退既有二次读取。
        if isinstance(opened_view, ConversationView):
            view = opened_view
        else:
            view = _read_chat_without_identity_block(
                ctx, actions, ref, recovery=recovery, stage="capture_read",
            )
    if target_latest_inbound:
        view = find_latest_inbound_view(ctx, actions, ref, view)
    conversation_key = _register_conversation(ctx, ref)
    history = (
        collect_conversation_history(
            ctx, actions, ref, view, conversation_key=conversation_key,
        )
        if include_history else {"messages": [], "skip_reason": "target_mode"}
    )
    return {
        "ctx": ctx,
        "ref": ref,
        "view": view,
        "history": history,
        "conversation_key": conversation_key,
        "observation_key": key,
        "capture_key": capture_key,
        "decision_id": decision_id,
    }


def load_saved_conversation_ref(
    connection: sqlite3.Connection, conversation_key: str,
) -> ConversationRef | None:
    """按已保存会话键恢复定位所需的引用，不从设备列表补查身份。"""

    row = connection.execute(
        """SELECT contact_name, company, position FROM hr_conversations
           WHERE platform = 'boss' AND conversation_key = ?""",
        (conversation_key,),
    ).fetchone()
    if row is None:
        return None
    message_id = None
    capture = connection.execute(
        """SELECT decision_value FROM workflow_decisions
           WHERE workflow_id = ? AND decision_type = 'hr_capture'
             AND subject_type = 'capture'
           ORDER BY id DESC""",
        (records.HR_WORKFLOW_ID,),
    )
    for capture_row in capture:
        try:
            payload = json.loads(capture_row["decision_value"])
            if payload.get("conversation_key") != conversation_key:
                continue
            message_id = payload.get("ref", {}).get("message_id")
            break
        except (TypeError, json.JSONDecodeError, AttributeError):
            continue
    return ConversationRef(
        contact=row["contact_name"], company=row["company"], job=row["position"],
        message_id=message_id,
    )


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


def _open_pending_conversation(
    ctx: RunContext, actions: BossActions, ref: ConversationRef,
) -> ConversationView:
    """在本轮预算内从当前位置向两端寻找原待办，命中后按最新列表复核并打开一次。"""

    if ref.identity_ambiguous or conversation_identity(ref) is None:
        raise records.RecordError("pending_identity_unavailable")
    listing = actions.read_conversation_list(timeout_s=_timeout(ctx))
    directions = ("up",) if listing.bottom_reached else ("up", "down")
    for direction in directions:
        seen = set()
        scrolls = 0
        while True:
            if any(matches_conversation_ref(row, ref) for row in listing.items):
                return actions.open_conversation(ref, timeout_s=_timeout(ctx))
            boundary = listing.top_reached if direction == "up" else listing.bottom_reached
            if boundary or not listing.viewport_id or listing.viewport_id in seen:
                break
            if scrolls >= PENDING_SCAN_SCROLL_LIMIT:
                # 单方向超过扫描上限仍未见目标：停止并交由既有 target_unavailable
                # 暂停，不在无限预算下继续追逐持续变化的列表视口。
                break
            seen.add(listing.viewport_id)
            scrolls += 1
            listing = actions.scroll_conversations(direction, timeout_s=_timeout(ctx))
    raise records.RecordError("target_unavailable")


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
    ref = ConversationRef.from_payload(observation['ref'])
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
            lambda: _open_pending_conversation(owner, actions, ref),
            ctx=owner,
            actions=actions,
            ref=ref,
            expected_page=PageKind.CHAT,
            recovery=recovery,
            stage="resume_open",
        )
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
    previous = records.load_hr_capture(owner.connection, capture_key)
    if previous and (previous.get("context_refs") or [None])[-1] != view.context_ref:
        # 改变视口后重新审核并独立保存；原观察和原快照仍可查询。
        capture_key = _capture_key(f"{observation_key}:{view.context_ref}")
    if conversation_key is None:
        conversation_key = _register_conversation(owner, ref)
    history = collect_conversation_history(
        owner, actions, ref, view, conversation_key=conversation_key,
    )
    return {
        "ctx": owner,
        "ref": ref,
        "view": view,
        "history": history,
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
    "commit_capture",
    "message_key_for",
    "new_capture_keys",
    "outbound_message_key_for_view",
    "prepare_capture",
    "resume_unread",
]
