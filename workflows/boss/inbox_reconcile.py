"""Inbox unknown-resume 核对：只读检查聊天顶部入口并收敛历史 unknown。

只打开保存身份的会话、读取顶部标签/系统行，不发送、不删除；根据
resume 状态把 discovery、graph_action 与 pending followup 收敛为
performed/not_performed，无法判断时保持 unknown。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Literal

from actions.boss import BossActions
from actions.boss import shortcuts
from actions.boss import ConversationRef, BossActionError, PageKind

from .. import records
from ..context import RunContext


@dataclass(frozen=True)
class InboxReconcileTarget:
    """一条 reconcile 待办及其历史 discovery/graph_action 的精确主键。"""

    item_id: str
    conversation_key: str
    followup_id: int
    discovery_id: int
    graph_action_id: int
    ref: ConversationRef


@dataclass(frozen=True)
class InboxReconcileResult:
    """只读核对结论；evidence 只含状态词，不含聊天正文或身份原文。"""

    status: Literal["performed", "not_performed", "superseded", "unknown", "blocked"]
    reason: str | None
    resume_state: str
    evidence: dict


def resume_state_from_xml(xml: str) -> str:
    """按顶部标签和明确系统行判断 resume 是否已发送/请求中/仍可执行。"""

    labels = shortcuts.classify_top_entry_labels(xml)
    if shortcuts.resume_already_sent(xml):
        return "performed"
    state = labels.get("resume", "unknown")
    if state in {"done", "requested"}:
        return "performed"
    if state == "executable":
        return "not_performed"
    return "unknown"


def _blocked(reason: str, *, resume_state: str = "unknown") -> InboxReconcileResult:
    """构造安全的 blocked 结果。"""

    return InboxReconcileResult(
        "blocked", reason, resume_state,
        {"source": "inbox_reconcile", "resume_state": resume_state},
    )


def _remaining(deadline: float) -> float:
    """返回共享预算剩余秒数。"""

    return max(0.0, deadline - time.monotonic())


def _read_chat_xml(
    actions: BossActions, ref: ConversationRef, *, deadline: float,
) -> str | None:
    """在当前 CHAT 核验身份后读取 XML；失败返回 None。"""

    actions.read_conversation(expected_ref=ref, timeout_s=_remaining(deadline))
    page, xml = actions.read_page_snapshot(timeout_s=_remaining(deadline))
    return xml if page.kind == PageKind.CHAT else None


def run_inbox_reconcile(
    target: InboxReconcileTarget,
    *,
    actions: BossActions,
    timeout_s: float = 90.0,
) -> InboxReconcileResult:
    """只读打开目标会话并判断 resume 状态；不写库、不发送、不删除。"""

    if not isinstance(target, InboxReconcileTarget):
        raise ValueError("inbox_reconcile_target_invalid")
    if type(timeout_s) not in (int, float) or timeout_s <= 0:
        raise ValueError("inbox_reconcile_timeout_invalid")
    deadline = time.monotonic() + float(timeout_s)
    filter_changed = False
    original_filter: bool | None = None
    try:
        page = actions.inspect_page(timeout_s=_remaining(deadline))
        if page.kind == PageKind.CHAT:
            xml = _read_chat_xml(actions, target.ref, deadline=deadline)
            if xml is None:
                return _blocked("chat_identity_unconfirmed")
            state = resume_state_from_xml(xml)
            return InboxReconcileResult(
                "performed" if state == "performed"
                else "not_performed" if state == "not_performed" else "unknown",
                None if state != "unknown" else "resume_state_unknown",
                state,
                {"source": "inbox_reconcile", "resume_state": state},
            )
        if page.kind != PageKind.MESSAGES:
            page = actions.open_messages(timeout_s=_remaining(deadline))
            if page.kind != PageKind.MESSAGES:
                return _blocked("unsupported_page")
        listing = actions.read_conversation_list(timeout_s=_remaining(deadline))
        original_filter = listing.filter_active
        if original_filter is None:
            return _blocked("filter_state_unknown")
        if original_filter:
            cleared = actions.set_conversation_filter("all", timeout_s=_remaining(deadline))
            if cleared.filter_active is not False:
                return _blocked("filter_clear_unconfirmed")
            filter_changed = True
        location = actions.locate_conversation(target.ref, timeout_s=_remaining(deadline))
        if location.status == "ambiguous":
            return _blocked("conversation_ambiguous")
        if location.status != "found":
            if location.budget_exhausted:
                return _blocked("conversation_scan_incomplete")
            return InboxReconcileResult(
                "superseded", "conversation_not_found", "not_found",
                {"source": "inbox_reconcile", "resume_state": "not_found",
                 "scans": location.scans},
            )
        actions.open_conversation(target.ref, timeout_s=_remaining(deadline))
        page, xml = actions.read_page_snapshot(timeout_s=_remaining(deadline))
        if page.kind != PageKind.CHAT or not xml:
            return _blocked("chat_unconfirmed")
        state = resume_state_from_xml(xml)
        return InboxReconcileResult(
            "performed" if state == "performed"
            else "not_performed" if state == "not_performed" else "unknown",
            None if state != "unknown" else "resume_state_unknown",
            state,
            {"source": "inbox_reconcile", "resume_state": state},
        )
    except BossActionError as error:
        return _blocked(error.reason or "action_failed")
    finally:
        try:
            actions.return_to("messages", timeout_s=_remaining(deadline))
        except BossActionError:
            pass
        if filter_changed:
            try:
                actions.restore_conversation_filter(
                    original_active=True, timeout_s=_remaining(deadline),
                )
            except BossActionError:
                pass


def find_reconcile_target(
    conn, item: dict,
) -> InboxReconcileTarget | None:
    """从 Inbox item 找到对应 unknown discovery 和 unread_resume graph_action。"""

    conversation_key = item.get("conversation_key")
    followup_id = item.get("followup_id")
    if not isinstance(conversation_key, str) or not conversation_key:
        return None
    if type(followup_id) is not int or followup_id <= 0:
        return None
    discovery = None
    for row in records.unresolved_unread_discoveries(conn):
        if row["action_result"] != "unknown":
            continue
        try:
            payload = json.loads(row["decision_value"])
        except (TypeError, ValueError):
            continue
        if payload.get("conversation_key") != conversation_key:
            continue
        observation = payload.get("observation") or {}
        if not isinstance(observation.get("ref"), dict):
            continue
        discovery = (int(row["decision_id"]), observation["ref"])
        break
    if discovery is None:
        return None
    graph = conn.execute(
        """SELECT id, decision_value FROM workflow_decisions
           WHERE decision_type = 'graph_action' AND subject_key = ?
             AND action_result = 'unknown' ORDER BY id DESC LIMIT 1""",
        (conversation_key,),
    ).fetchone()
    if graph is None:
        return None
    try:
        payload = json.loads(graph["decision_value"])
    except (TypeError, ValueError):
        return None
    if payload.get("action_type") != "unread_resume":
        return None
    try:
        ref = ConversationRef.from_payload(discovery[1])
    except (TypeError, ValueError):
        return None
    return InboxReconcileTarget(
        item_id=str(item.get("item_id") or ""),
        conversation_key=conversation_key,
        followup_id=followup_id,
        discovery_id=discovery[0],
        graph_action_id=int(graph["id"]),
        ref=ref,
    )


def apply_inbox_reconcile(
    ctx: RunContext,
    target: InboxReconcileTarget,
    result: InboxReconcileResult,
) -> bool:
    """把只读结论写回 graph_action、followup 和 discovery；unknown 不写。"""

    if result.status not in {"performed", "not_performed", "superseded"}:
        return False
    evidence = dict(result.evidence)
    records.reconcile_unknown_unread_resume(
        ctx,
        discovery_id=target.discovery_id,
        graph_action_id=target.graph_action_id,
        followup_id=target.followup_id,
        subject_key=target.conversation_key,
        result=result.status,
        evidence=evidence,
        note=f"reconciled_resume_{result.status}",
    )
    return True


__all__ = [
    "InboxReconcileTarget",
    "InboxReconcileResult",
    "resume_state_from_xml",
    "run_inbox_reconcile",
    "find_reconcile_target",
    "apply_inbox_reconcile",
]
