"""Inbox unknown-resume 核对：只读检查聊天顶部入口并收敛历史 unknown。

只打开保存身份的会话、读取顶部标签/系统行，不发送、不删除；根据
resume 状态把 discovery、graph_action 与 pending followup 收敛为
performed/not_performed，无法判断时保持 unknown。
"""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from typing import Any, Callable, Literal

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
    discovery_id: int | None
    graph_action_id: int
    ref: ConversationRef
    action_type: str = "unread_resume"


@dataclass(frozen=True)
class InboxReconcileResult:
    """只读核对结论；evidence 只含状态词，不含聊天正文或身份原文。"""

    status: Literal["performed", "not_performed", "superseded", "unknown", "blocked"]
    reason: str | None
    resume_state: str
    evidence: dict
    filter_restore: Literal[
        "restored", "failed", "not_needed", "not_restored_original_mode_unknown",
    ] = "not_needed"


@dataclass(frozen=True)
class InboxReconcileCapture:
    """一条 reconcile 目标的只读设备取证结果；判定可在设备阶段之后并行执行。"""

    target: InboxReconcileTarget
    xml: str | None = None
    result: InboxReconcileResult | None = None
    filter_restore: Literal[
        "restored", "failed", "not_needed", "not_restored_original_mode_unknown",
    ] = "not_needed"


def action_entry_kind(action_type: str) -> str | None:
    """把顶部入口动作类型映射到顶部标签语义（resume/wechat/phone）。"""

    if action_type == "unread_resume":
        return "resume"
    if action_type in {"unread_wechat_entry", "unread_wechat_confirm"}:
        return "wechat"
    if action_type in {"unread_phone_entry", "unread_phone_confirm"}:
        return "phone"
    return None


def entry_state_from_xml(xml: str, action_type: str = "unread_resume") -> str:
    """按顶部标签和明确简历系统行判断指定动作 performed/not_performed/unknown。"""

    kind = action_entry_kind(action_type)
    if kind is None:
        return "unknown"
    if kind == "resume" and shortcuts.resume_already_sent(xml):
        return "performed"
    label = shortcuts.classify_top_entry_labels(xml).get(kind, "unknown")
    if label in {"requested", "done"}:
        return "performed"
    if label == "executable":
        return "not_performed"
    return "unknown"


def resume_state_from_xml(xml: str) -> str:
    """按顶部标签和明确系统行判断 resume 是否已发送/请求中/仍可执行。"""

    return entry_state_from_xml(xml, "unread_resume")


def _blocked(reason: str, *, resume_state: str = "unknown") -> InboxReconcileResult:
    """构造安全的 blocked 结果。"""

    return InboxReconcileResult(
        "blocked", reason, resume_state,
        {"source": "inbox_reconcile", "resume_state": resume_state},
    )


def _remaining(deadline: float) -> float:
    """返回共享预算剩余秒数。"""

    return max(0.0, deadline - time.monotonic())


_FILTER_MODES = frozenset({"all", "unread", "read"})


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


def _with_restore(result: InboxReconcileResult, state: str) -> InboxReconcileResult:
    """把筛选恢复状态同时写入结果字段与 evidence 审计字典。"""

    evidence = dict(result.evidence)
    evidence["filter_restore"] = state
    return replace(result, filter_restore=state, evidence=evidence)


def _capture_restore(capture: InboxReconcileCapture, state: str) -> InboxReconcileCapture:
    """附加筛选恢复状态到取证结果；已有判定结果同步写入字段与 evidence。"""

    if state == "not_needed" and capture.filter_restore == "not_needed":
        return capture
    result = capture.result
    if result is not None:
        result = _with_restore(result, state)
    return replace(capture, result=result, filter_restore=state)


def _read_chat_xml(
    actions: BossActions, ref: ConversationRef, *, deadline: float,
) -> str | None:
    """在当前 CHAT 核验身份后读取 XML；失败返回 None。"""

    actions.read_conversation(expected_ref=ref, timeout_s=_remaining(deadline))
    page, xml = actions.read_page_snapshot(timeout_s=_remaining(deadline))
    return xml if page.kind == PageKind.CHAT else None


def capture_inbox_reconcile(
    target: InboxReconcileTarget,
    *,
    actions: BossActions,
    timeout_s: float = 90.0,
) -> InboxReconcileCapture:
    """只读打开目标会话并保存 XML 证据；不做状态判定、不写库、不发送。

    同一手机上的设备交互必须串行调用本函数；返回的 XML 是不可变证据，
    可由 ``judge_inbox_reconcile_capture`` 在设备阶段之后并行判定。
    """

    if not isinstance(target, InboxReconcileTarget):
        raise ValueError("inbox_reconcile_target_invalid")
    if type(timeout_s) not in (int, float) or timeout_s <= 0:
        raise ValueError("inbox_reconcile_timeout_invalid")
    deadline = time.monotonic() + float(timeout_s)
    filter_cleared = False
    original_mode: str | None = None
    restore_state = "not_needed"

    def capture_before_restore() -> InboxReconcileCapture:
        """只读取证与清除筛选；原筛选恢复由串行收尾统一处理。"""

        nonlocal filter_cleared, original_mode, restore_state
        try:
            page = actions.inspect_page(timeout_s=_remaining(deadline))
            if page.kind == PageKind.CHAT:
                try:
                    xml = _read_chat_xml(actions, target.ref, deadline=deadline)
                except BossActionError as error:
                    if error.reason not in {"identity_mismatch", "identity_unavailable"}:
                        raise
                    # 当前在其它会话聊天页：只读回列表后按保存身份重新定位，不直接 blocked。
                    page = actions.open_messages(timeout_s=_remaining(deadline))
                    if page.kind != PageKind.MESSAGES:
                        return InboxReconcileCapture(target, result=_blocked("unsupported_page"))
                else:
                    if xml is None:
                        return InboxReconcileCapture(target, result=_blocked("chat_identity_unconfirmed"))
                    return InboxReconcileCapture(target, xml=xml)
            if page.kind != PageKind.MESSAGES:
                page = actions.open_messages(timeout_s=_remaining(deadline))
                if page.kind != PageKind.MESSAGES:
                    return InboxReconcileCapture(target, result=_blocked("unsupported_page"))
            listing = actions.read_conversation_list(timeout_s=_remaining(deadline))
            original_filter = listing.filter_active
            if original_filter is None:
                return InboxReconcileCapture(target, result=_blocked("filter_state_unknown"))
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
                    return _capture_restore(
                        InboxReconcileCapture(
                            target, result=_blocked(error.reason or "action_failed"),
                        ),
                        restore_state,
                    )
                if getattr(cleared, "filter_active", None) is not False:
                    restore_state = _recover_filter_after_clear_failure(
                        actions, original_mode, deadline=deadline,
                    )
                    return _capture_restore(
                        InboxReconcileCapture(
                            target, result=_blocked("filter_clear_unconfirmed"),
                        ),
                        restore_state,
                    )
                filter_cleared = True
            location = actions.locate_conversation(target.ref, timeout_s=_remaining(deadline))
            if location.status == "ambiguous":
                return InboxReconcileCapture(target, result=_blocked("conversation_ambiguous"))
            if location.status != "found":
                if location.budget_exhausted:
                    return InboxReconcileCapture(target, result=_blocked("conversation_scan_incomplete"))
                return InboxReconcileCapture(target, result=InboxReconcileResult(
                    "superseded", "conversation_not_found", "not_found",
                    {"source": "inbox_reconcile", "resume_state": "not_found",
                     "scans": location.scans},
                ))
            actions.open_conversation(target.ref, timeout_s=_remaining(deadline))
            page, xml = actions.read_page_snapshot(timeout_s=_remaining(deadline))
            if page.kind != PageKind.CHAT or not xml:
                return InboxReconcileCapture(target, result=_blocked("chat_unconfirmed"))
            return InboxReconcileCapture(target, xml=xml)
        except BossActionError as error:
            return InboxReconcileCapture(target, result=_blocked(error.reason or "action_failed"))

    capture = capture_before_restore()
    try:
        actions.return_to("messages", timeout_s=_remaining(deadline))
    except Exception:  # noqa: BLE001 - 清理调用失败不覆盖已取得或已判定的核对结果
        pass
    if filter_cleared:
        if original_mode is None:
            restore_state = "not_restored_original_mode_unknown"
        elif _restore_filter_mode(actions, original_mode, deadline=deadline):
            restore_state = "restored"
        else:
            return InboxReconcileCapture(
                target, result=_blocked("filter_restore_failed"), filter_restore="failed",
            )
    return _capture_restore(capture, restore_state)


def judge_inbox_reconcile_capture(capture: InboxReconcileCapture) -> InboxReconcileResult:
    """基于已保存 XML 证据判定 resume 状态；不访问设备、不写库。"""

    if not isinstance(capture, InboxReconcileCapture):
        raise ValueError("inbox_reconcile_capture_invalid")
    if capture.result is not None:
        result = capture.result
        if result.filter_restore != "not_needed":
            return result
        if capture.filter_restore != "not_needed":
            return _with_restore(result, capture.filter_restore)
        return result
    if not isinstance(capture.xml, str):
        result = _blocked("chat_unconfirmed")
        return _with_restore(result, capture.filter_restore) if capture.filter_restore != "not_needed" else result
    action_type = capture.target.action_type
    state = entry_state_from_xml(capture.xml, action_type)
    unknown_reason = (
        "resume_state_unknown"
        if action_type == "unread_resume" else "entry_state_unknown"
    )
    result = InboxReconcileResult(
        "performed" if state == "performed"
        else "not_performed" if state == "not_performed" else "unknown",
        None if state != "unknown" else unknown_reason,
        state,
        {"source": "inbox_reconcile", "resume_state": state,
         "action_type": action_type, "entry_state": state},
    )
    return _with_restore(result, capture.filter_restore) if capture.filter_restore != "not_needed" else result


def run_inbox_reconcile(
    target: InboxReconcileTarget,
    *,
    actions: BossActions,
    timeout_s: float = 90.0,
) -> InboxReconcileResult:
    """只读打开目标会话并判断 resume 状态；不写库、不发送、不删除。"""

    return judge_inbox_reconcile_capture(
        capture_inbox_reconcile(target, actions=actions, timeout_s=timeout_s)
    )


def run_inbox_reconcile_batch(
    targets: list[InboxReconcileTarget] | tuple[InboxReconcileTarget, ...],
    *,
    actions: BossActions,
    timeout_s: float | None = 90.0,
    max_workers: int = 4,
    judge: Callable[[InboxReconcileCapture], InboxReconcileResult] = judge_inbox_reconcile_capture,
) -> list[InboxReconcileResult]:
    """批量只读核对：设备取证串行，XML 判定有界并行，返回顺序与输入一致。

    设备取证仍在同一 serial 上逐条打开会话；判定只读取保存的 XML，
    不访问设备或数据库。调用方必须按返回顺序串行写回记录。
    ``timeout_s=None`` 表示整批无总时效，但每条取证仍受单目标 90 秒
    设备调用耗时上限约束。
    """

    if timeout_s is not None and (
        type(timeout_s) not in (int, float) or timeout_s <= 0
    ):
        raise ValueError("inbox_reconcile_timeout_invalid")
    if type(max_workers) is not int or max_workers <= 0:
        raise ValueError("inbox_reconcile_workers_invalid")
    ordered = list(targets)
    if not ordered:
        return []
    deadline = None if timeout_s is None else time.monotonic() + float(timeout_s)
    captures: list[InboxReconcileCapture] = []
    for target in ordered:
        if deadline is None:
            capture_timeout = 90.0
        else:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                captures.append(InboxReconcileCapture(
                    target=target, result=_blocked("budget_exhausted"),
                ))
                continue
            capture_timeout = remaining
        captures.append(capture_inbox_reconcile(
            target, actions=actions, timeout_s=capture_timeout,
        ))

    def safe_judge(capture: InboxReconcileCapture) -> InboxReconcileResult:
        """把并行判定中的意外异常收敛为 blocked，保持原因稳定。"""

        try:
            return judge(capture)
        except Exception:  # noqa: BLE001 - 判定失败不能影响其它证据
            return _blocked("reconcile_judge_failed")

    with ThreadPoolExecutor(
        max_workers=min(max_workers, len(captures)),
        thread_name_prefix="inbox-reconcile",
    ) as pool:
        return list(pool.map(safe_judge, captures))


def find_reconcile_target(
    conn, item: dict,
) -> InboxReconcileTarget | None:
    """从 Inbox item 找到对应未知 discovery 与顶部入口 graph_action。"""

    conversation_key = item.get("conversation_key")
    followup_id = item.get("followup_id")
    if not isinstance(conversation_key, str) or not conversation_key:
        return None
    if type(followup_id) is not int or followup_id <= 0:
        return None
    action_type = item.get("unknown_action_type")
    if not isinstance(action_type, str) or not action_type:
        followup = conn.execute(
            "SELECT decision_value FROM workflow_decisions WHERE id = ?"
            " AND decision_type = 'hr_followup' AND subject_type = 'message'",
            (followup_id,),
        ).fetchone()
        if followup is not None:
            try:
                action_type = json.loads(followup["decision_value"]).get("unknown_action_type")
            except (TypeError, ValueError, AttributeError):
                action_type = None
    if action_type not in records.UNREAD_TOP_ENTRY_ACTION_TYPES:
        return None

    graph = None
    for row in conn.execute(
        """SELECT id, operation_id, decision_value FROM workflow_decisions
           WHERE decision_type = 'graph_action' AND subject_type = 'conversation'
             AND subject_key = ? AND action_result = 'unknown'
           ORDER BY id DESC""",
        (conversation_key,),
    ):
        try:
            payload = json.loads(row["decision_value"])
        except (TypeError, ValueError):
            continue
        if (isinstance(payload, dict) and payload.get("action_type") == action_type
                and payload.get("state") == "unknown"):
            graph = row
            break
    if graph is None:
        return None

    discovery_id = None
    discovery_ref = None
    fallback = None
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
        candidate = (int(row["decision_id"]), observation["ref"])
        if fallback is None:
            fallback = candidate
        if row["operation_id"] == graph["operation_id"]:
            discovery_id, discovery_ref = candidate
            break
    if discovery_id is None and fallback is not None:
        discovery_id, discovery_ref = fallback
    if discovery_id is not None and not isinstance(discovery_ref, dict):
        return None
    ref_source = discovery_ref
    if ref_source is None:
        # 只有 graph_action/unknown followup 而无 discovery 时，仍用已存身份只读核对。
        ref_source = {
            "company": item.get("company"), "contact": item.get("contact_name"),
            "job": item.get("position"), "identity_ambiguous": False,
        }
        if not ref_source["company"] and not ref_source["job"]:
            return None
    try:
        ref = ConversationRef.from_payload(ref_source)
    except (TypeError, ValueError):
        return None
    return InboxReconcileTarget(
        item_id=str(item.get("item_id") or ""),
        conversation_key=conversation_key,
        followup_id=followup_id,
        discovery_id=discovery_id,
        graph_action_id=int(graph["id"]),
        ref=ref,
        action_type=action_type,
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
    if target.action_type == "unread_resume" and target.discovery_id is not None:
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
    else:
        records.reconcile_unknown_unread_action(
            ctx,
            discovery_id=target.discovery_id,
            graph_action_id=target.graph_action_id,
            followup_id=target.followup_id,
            subject_key=target.conversation_key,
            action_type=target.action_type,
            result=result.status,
            evidence=evidence,
            note=f"reconciled_{target.action_type}_{result.status}",
        )
    return True


__all__ = [
    "InboxReconcileTarget",
    "InboxReconcileResult",
    "InboxReconcileCapture",
    "resume_state_from_xml",
    "action_entry_kind",
    "entry_state_from_xml",
    "capture_inbox_reconcile",
    "judge_inbox_reconcile_capture",
    "run_inbox_reconcile",
    "run_inbox_reconcile_batch",
    "find_reconcile_target",
    "apply_inbox_reconcile",
]
