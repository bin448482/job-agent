"""采集单个未读 HR 会话；打开前保存发现，重启后按原身份恢复。"""

import hashlib
import json
from dataclasses import replace

from actions.boss import BossActions, PageKind
from actions.boss.messages import ConversationKind, ConversationRef, ConversationSummary, ConversationView, Message
from workflows import records
from workflows.context import RunContext


def _timeout(ctx: RunContext) -> float:
    """每次设备操作都共享本轮剩余时间。"""
    remaining = min(ctx.remaining_seconds(), ctx.timeout_s)
    if remaining <= 0:
        raise records.RecordError("capture_budget_exhausted")
    return remaining


def capture_unread(
    ctx: RunContext, actions: BossActions, row: ConversationSummary, *, defer_completion: bool = False,
) -> dict:
    """从本次列表发现打开一个已确认未读 HR。未完成的旧发现由恢复入口接管。"""
    if row.kind != ConversationKind.HR or row.unread is not True:
        raise records.RecordError("confirmed_unread_hr_required")
    ref = row.ref
    key = records.register_boss_hr(ctx, ref)
    decision_id, fresh = records.save_unread_discovery(ctx, key, observation={
        "ref": {"stable_id": ref.stable_id, "contact": ref.contact, "company": ref.company, "job": ref.job},
        "unread_evidence": row.unread_evidence, "kind_evidence": row.kind_evidence,
        "row_evidence": row.row_evidence, "unread_count": row.unread_count,
    })
    if not fresh:
        raise records.RecordError("unread_discovery_requires_reconciliation")
    view = actions.open_conversation(ref, timeout_s=_timeout(ctx))
    if not ref.stable_id:
        view = actions.read_conversation(expected_ref=ref, timeout_s=_timeout(ctx))
    return _collect(ctx, actions, ref, key, decision_id, view, defer_completion=defer_completion)


def resume_unread(
    ctx: RunContext, actions: BossActions, decision_id: int, *, defer_completion: bool = False,
) -> dict:
    """只恢复指定 pending：当前聊天只读核身，消息列表按原身份打开，不依赖角标。"""
    pending = next((r for r in records.unresolved_unread_discoveries(ctx.connection)
                    if r['decision_id'] == decision_id and r['action_result'] == 'pending'), None)
    if pending is None:
        raise records.RecordError("pending_discovery_unavailable")
    observation = json.loads(pending['decision_value']).get('observation')
    if not observation or not observation.get('ref'):
        raise records.RecordError("pending_identity_unavailable")
    ref = ConversationRef(**observation['ref'])
    owner = replace(ctx, operation_id=pending['operation_id'])
    page = actions.inspect_page(timeout_s=_timeout(ctx))
    if page.kind == PageKind.CHAT:
        view = actions.read_conversation(expected_ref=ref, timeout_s=_timeout(ctx))
    elif page.kind == PageKind.MESSAGES:
        view = actions.open_conversation(ref, timeout_s=_timeout(ctx))
        if not ref.stable_id:
            view = actions.read_conversation(expected_ref=ref, timeout_s=_timeout(ctx))
    else:
        raise records.RecordError("pending_target_unavailable")
    return _collect(owner, actions, ref, pending['conversation_key'], decision_id, view,
                    defer_completion=defer_completion)


def _signature(message: Message) -> tuple:
    """按顺序对齐视口；坐标和单屏序号不属于消息身份。"""
    return (message.message_id, message.direction.value, message.type.value, message.content, message.timestamp_text)


def _collect(ctx: RunContext, actions: BossActions, ref: ConversationRef, key: str,
             decision_id: int, view: ConversationView, *, defer_completion: bool = False) -> dict:
    """在最新尾部向前找我方回复或历史起点，仅合并有唯一边界重叠的视口。"""
    seen = set()
    refs = []
    while view.latest_tail_visible is not True and view.context_ref not in seen:
        seen.add(view.context_ref)
        refs.append(view.context_ref)
        view = actions.scroll_conversation('down', expected_ref=ref, timeout_s=_timeout(ctx))
    tail = view.latest_tail_visible is True
    messages = list(view.messages)
    reason = None if tail else 'latest_tail_unproven'
    missing = set(view.missing_or_truncated)
    refs.append(view.context_ref)
    while not reason and not view.history_start_visible and not any(m.direction == 'outbound' for m in messages):
        older = actions.scroll_conversation('up', expected_ref=ref, timeout_s=_timeout(ctx))
        refs.append(older.context_ref)
        before = [_signature(m) for m in older.messages]
        after = [_signature(m) for m in messages]
        overlaps = [n for n in range(1, min(len(before), len(after)) + 1) if before[-n:] == after[:n]]
        if len(overlaps) != 1 or (overlaps[0] == len(before) and not older.history_start_visible):
            reason = 'history_overlap_unproven'
            break
        messages = list(older.messages[:-overlaps[0]]) + messages
        missing.update(older.missing_or_truncated)
        view = older

    boundary = max((i for i, m in enumerate(messages) if m.direction == 'outbound'), default=-1)
    segment = [m for m in messages[boundary+1:] if m.direction != 'system']
    if not reason and any(m.direction != 'inbound' or m.type != 'text' or not m.content for m in segment):
        reason = 'unsupported_or_ambiguous_segment'
    if not reason and not segment and boundary < 0:
        reason = 'no_inbound_evidence'
    ids = [m.message_id for m in messages if m.message_id]
    if len(ids) != len(set(ids)):
        reason = 'duplicate_message_identity'
    anchor = 'history_start' if boundary < 0 and view.history_start_visible else None
    if boundary >= 0 and messages[boundary].message_id:
        anchor = 'outbound:' + messages[boundary].message_id
    entries = []
    for index, m in enumerate(segment):
        if reason:
            break
        if m.message_id:
            identity = ('id', m.message_id)
        elif anchor is not None:
            identity = ('relative', anchor, index, _signature(m))
        else:
            reason = 'message_identity_unproven'
            break
        digest = hashlib.sha256(json.dumps((key, identity), ensure_ascii=False).encode()).hexdigest()
        entries.append((f'boss:unread:{digest}', m.content))
    if reason:
        entries.clear()
    result = 'needs_review' if reason else ('performed' if entries else 'already_answered')
    capture = {"conversation_key": key, "decision_id": decision_id, "operation_id": ctx.operation_id,
               "result": result, "reason": reason, "observed_at": ctx.now_local(),
               "latest_tail_visible": tail, "segment_complete": not reason, "scope": "observed_viewports",
               "history_start_visible": view.history_start_visible,
               "missing_or_truncated": sorted(missing), "context_refs": refs,
               "messages": [dict(zip(('id', 'direction', 'type', 'content', 'timestamp'), _signature(m))) for m in messages],
               "inbound_keys": [entry[0] for entry in entries]}
    records.commit_hr_capture(ctx, decision_id, capture, entries, complete=not defer_completion)
    return capture
