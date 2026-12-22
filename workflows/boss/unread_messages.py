"""编排 BOSS 未读 HR 的列表扫描、语义决策、待办与核验回复闭环。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from actions.boss import BossActions, BossActionError, PageKind, PageState
from actions.boss.messages import (
    ConversationRef,
    ConversationView,
    Message,
    MessageDirection,
    MessageType,
    SendTextResult,
)
from config.settings import Settings
from database.models import HRMessage
from workflows.context import RunContext
from workflows.decision import WorkflowDecision
from workflows.records import RecordError
from workflows import records
from doctor.runtime import diagnose_runtime_fault

from .checkpoint import CheckpointStore, target_payload
from .unread_recovery import UnreadRecovery

if TYPE_CHECKING:
    from llm.schemas import Profile
    from .hr_decision import HrDecision

DecisionAdapter = Callable[..., Any]
HoldingAdapter = Callable[..., Any]


class _UnreadWorkflowPause(Exception):
    """让列表处理在筛选恢复收尾前退出当前工作流。"""

    def __init__(self, reason: str, page: PageKind) -> None:
        """保存稳定原因码和最近确认的页面类型。"""

        self.reason = reason
        self.page = page
        super().__init__(reason)


class _UnreadConversationLimit(Exception):
    """End the scan immediately after returning to the list at its conversation cap."""

    def __init__(self, page: PageKind) -> None:
        """Keep the confirmed list page for final reporting and filter restoration."""

        self.page = page
        super().__init__("conversation_limit_reached")


def _timeout(ctx: RunContext) -> float:
    """把设备动作限制在本轮总预算及动作预算内。"""

    remaining = min(ctx.remaining_seconds(), ctx.timeout_s)
    if remaining <= 0:
        raise RecordError("unread_budget_exhausted")
    return remaining


def _read_message_list(
    ctx: RunContext,
    actions: BossActions,
    recovery: dict[str, Any],
    ui_recovery: UnreadRecovery | None = None,
    *,
    include_screenshot: bool = True,
    before: tuple[PageState, str | None] | None = None,
) -> Any:
    """读取列表并透传截图选项与可选复用快照；只读故障允许一次核验后的恢复重读。

    ``before`` 仅在首次读取时传入：由动作层核对前台后复用新鲜 XML，仍重新截图
    配对，任一守卫不满足即回退完整读取；恢复重读不沿用旧快照。
    """

    options: dict[str, Any] = {
        "timeout_s": _timeout(ctx),
        "include_screenshot": include_screenshot,
    }
    if before is not None:
        options["before"] = before
    try:
        return actions.read_conversation_list(**options)
    except BossActionError as error:
        if (ui_recovery is not None and error.page is not None
                and error.page.kind == PageKind.DIALOG):
            outcome = ui_recovery.recover(
                expected_page=PageKind.MESSAGES,
                target=None,
                stage="read_message_list",
                reason=error.reason,
            )
            if not outcome.recovered or outcome.page is None or outcome.page.kind != PageKind.MESSAGES:
                raise _UnreadWorkflowPause(
                    outcome.reason or "runtime_recovery_failed",
                    outcome.page.kind if outcome.page is not None else PageKind.UNKNOWN,
                ) from error
            try:
                return actions.read_conversation_list(
                    timeout_s=_timeout(ctx), include_screenshot=include_screenshot,
                )
            except BossActionError as reread_error:
                raise _UnreadWorkflowPause(
                    "runtime_recovery_failed",
                    reread_error.page.kind if reread_error.page else PageKind.UNKNOWN,
                ) from reread_error
        diagnosis = diagnose_runtime_fault(
            stage="read_conversation_list",
            reason=error.reason,
            effect_may_have_occurred=error.effect_may_have_occurred,
            attempts=recovery["attempts"],
        )
        event: dict[str, Any] = {
            "stage": "read_conversation_list",
            "reason": error.reason,
            "effect_may_have_occurred": error.effect_may_have_occurred,
            **diagnosis.to_dict(),
            "attempt": 0,
        }
        recovery["events"].append(event)
        if diagnosis.recovery_action is None:
            event["final_status"] = "stopped_without_replay"
            raise

        recovery["attempts"] += 1
        event["attempt"] = recovery["attempts"]
        try:
            page = actions.inspect_page(timeout_s=_timeout(ctx))
            event["recheck_page"] = page.kind.value
            if page.kind != PageKind.MESSAGES:
                event["final_status"] = "stopped_page_unconfirmed"
                raise _UnreadWorkflowPause("runtime_recovery_failed", page.kind)
            listing = actions.read_conversation_list(
                timeout_s=_timeout(ctx), include_screenshot=include_screenshot,
            )
            listing_page = getattr(listing, "page", None)
            listing_kind = getattr(listing_page, "kind", PageKind.UNKNOWN)
            event["reread_page"] = listing_kind.value
            if listing_kind != PageKind.MESSAGES:
                event["final_status"] = "stopped_page_unconfirmed"
                raise _UnreadWorkflowPause("runtime_recovery_failed", listing_kind)
            event["final_status"] = "resumed_after_verified_reread"
            return listing
        except _UnreadWorkflowPause:
            raise
        except BossActionError as recovery_error:
            event["recheck_error"] = recovery_error.reason
            event["final_status"] = "stopped_recheck_failed"
            page_kind = recovery_error.page.kind if recovery_error.page else PageKind.UNKNOWN
            raise _UnreadWorkflowPause("runtime_recovery_failed", page_kind) from recovery_error
        except RecordError as recovery_error:
            event["recheck_error"] = recovery_error.reason
            event["final_status"] = "stopped_recheck_failed"
            raise _UnreadWorkflowPause("runtime_recovery_failed", PageKind.UNKNOWN) from recovery_error
        except Exception as recovery_error:
            event["recheck_error"] = type(recovery_error).__name__
            event["final_status"] = "stopped_recheck_failed"
            raise _UnreadWorkflowPause("runtime_recovery_failed", PageKind.UNKNOWN) from recovery_error


def _capture_rows(rows: Any, *, prefix: str, order_start: int = 0) -> list[Message]:
    """把快照行恢复为对话消息；无稳定键时用带前缀的序号避免跨段冲突。"""

    if not isinstance(rows, list):
        raise RecordError("captured_context_invalid")
    messages: list[Message] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise RecordError("captured_context_invalid")
        direction_raw = row.get("direction")
        type_raw = row.get("type")
        try:
            direction = MessageDirection(direction_raw)
        except (TypeError, ValueError):
            direction = MessageDirection.UNKNOWN
        try:
            message_type = MessageType(type_raw)
        except (TypeError, ValueError):
            message_type = MessageType.UNKNOWN
        message_id = row.get("key")
        if not isinstance(message_id, str) or not message_id:
            message_id = row.get("id")
        if not isinstance(message_id, str) or not message_id:
            message_id = f"{prefix}:{index}"
        messages.append(Message(
            message_id=message_id,
            direction=direction,
            type=message_type,
            content=row.get("content") if isinstance(row.get("content"), str) else None,
            timestamp_text=row.get("timestamp") if isinstance(row.get("timestamp"), str) else None,
            order=order_start + index,
        ))
    return messages


def _capture_view(capture: dict[str, Any], ref: ConversationRef,
                  material: dict[str, Any] | None = None) -> ConversationView | tuple[ConversationView, dict[str, str]]:
    """恢复采集契约为 LLM 可读视口，并把消息证据键绑定到对应行。

    语义判断使用「补读历史 + 最新视口」的合并上下文；最新视口仍保持在后半段，
    目标消息键和发送前核对仍只按快照 ``messages`` 的最新视口计算。
    """

    rows = capture.get("messages")
    if not isinstance(rows, list):
        raise RecordError("captured_context_unavailable")
    history = _capture_rows(capture.get("history_messages") or [], prefix="history")
    messages = _capture_rows(rows, prefix="context", order_start=len(history))
    view = ConversationView(
        ref=ref,
        messages=tuple([*history, *messages]),
        read_scope=str(capture.get("scope") or "observed_viewports"),
        latest_tail_visible=capture.get("latest_tail_visible"),
        missing_or_truncated=tuple(capture.get("missing_or_truncated") or ()),
        context_ref=(capture.get("context_refs") or [None])[-1],
        history_start_visible=bool(capture.get("history_start_visible")),
    )
    if not material:
        return view
    stored = material.get("messages") or []
    snapshots = material.get("snapshots") or []
    def sig(direction: str, kind: str, content: str) -> tuple[str, str, str]:
        return direction, kind, content
    current_msgs = list(view.messages)
    seen: dict[tuple[str, str, str], int] = {}
    for message in current_msgs:
        key = sig(message.direction.value, message.type.value, message.content or "")
        seen[key] = seen.get(key, 0) + 1
    origins: dict[str, str] = {}
    stored_by_sig: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for row in stored:
        if isinstance(row.get("content"), str):
            key = sig(row["direction"], row["message_type"], row["content"])
            stored_by_sig.setdefault(key, []).append(row)
    for message in current_msgs:
        key = sig(message.direction.value, message.type.value, message.content or "")
        matches = stored_by_sig.get(key, [])
        if matches:
            row = matches.pop(0)
            origins[str(message.message_id)] = (
                "verified_outbound" if row["classification"] == "new_outbound_verified"
                else "visible_outbound" if row["classification"] == "unread_capture_outbound_v1"
                else "hr" if row["direction"] == "inbound"
                else "system" if row["direction"] == "system" else "unknown"
            )
    extras: list[Message] = []
    # 已存行的键可能与当前采集行相同但类型解析不同（例如同一卡片曾按 text 入库），
    # 此时按内容签名无法匹配；必须按键去重，否则同一键出现两行会让决策视口键冲突。
    used_keys = {str(message.message_id) for message in current_msgs if message.message_id}
    unmatched_keys = {row["message_key"] for rows in stored_by_sig.values() for row in rows}
    for row in stored:
        key = str(row["message_key"])
        if row["message_key"] in unmatched_keys and key not in used_keys:
            direction = MessageDirection(row["direction"])
            kind = MessageType(row["message_type"])
            origins[key] = ("verified_outbound" if row["classification"] == "new_outbound_verified"
                            else "visible_outbound" if row["classification"] == "unread_capture_outbound_v1"
                            else "hr" if direction == MessageDirection.INBOUND else "unknown")
            used_keys.add(key)
            extras.append(Message(message_id=key, direction=direction, type=kind,
                                  content=row["content"], timestamp_text=row.get("observed_at"), order=len(extras)))
    snapshot_max: dict[tuple[str, str, str], int] = {}
    snapshot_rows: dict[tuple[str, str, str], list[tuple[int, int, dict[str, Any]]]] = {}
    for snap in snapshots:
        counts: dict[tuple[str, str, str], int] = {}
        for group in ("history_messages", "messages"):
            rows = snap.get(group)
            if not isinstance(rows, list):
                continue
            for index, row in enumerate(rows):
                if not isinstance(row, dict) or not isinstance(row.get("content"), str):
                    continue
                key_sig = sig(str(row.get("direction") or "unknown"), str(row.get("type") or "unknown"), row["content"])
                counts[key_sig] = counts.get(key_sig, 0) + 1
                snapshot_rows.setdefault(key_sig, []).append((int(snap.get("id") or 0), index, row))
        for key_sig, count in counts.items():
            snapshot_max[key_sig] = max(snapshot_max.get(key_sig, 0), count)
    for key_sig, count in snapshot_max.items():
        existing = max(seen.get(key_sig, 0), sum(
            1 for item in stored if item["content"] is not None and
            sig(item["direction"], item["message_type"], item["content"]) == key_sig
        ))
        for ordinal, (snap_id, index, row) in enumerate(snapshot_rows[key_sig][:count], 1):
            if ordinal <= existing:
                continue
            import hashlib
            digest = hashlib.sha256(repr(key_sig).encode("utf-8")).hexdigest()[:12]
            snapshot_key = row.get("key")
            synthetic = snapshot_key if isinstance(snapshot_key, str) and snapshot_key else (
                f"ctx:snapshot:{snap_id}:{digest}:{ordinal}")
            if synthetic in used_keys:
                continue
            used_keys.add(synthetic)
            extras.append(Message(message_id=synthetic,
                direction=MessageDirection(row.get("direction", "unknown")),
                type=MessageType(row.get("type", "unknown")), content=row["content"],
                timestamp_text=row.get("timestamp"), order=len(extras)))
    if extras:
        current_msgs = sorted(extras, key=lambda m: (m.timestamp_text or "", m.order)) + current_msgs
    return ConversationView(
        ref=view.ref, messages=tuple(current_msgs), read_scope=view.read_scope,
        latest_tail_visible=view.latest_tail_visible, missing_or_truncated=view.missing_or_truncated,
        context_ref=view.context_ref, history_start_visible=view.history_start_visible,
    ), origins


def _disclosure_status(capture: dict[str, Any], profile: Profile) -> str:
    """仅在本次采集到明确披露证据时判定历史披露状态。

    披露可能出现在补读到的最早出站消息中，因此同时检查历史与最新视口。
    """

    messages = [*(capture.get("history_messages") or []), *(capture.get("messages") or [])]
    if any(
        row.get("direction") == "outbound"
        and isinstance(row.get("content"), str)
        and profile.identity.disclosure in row["content"]
        for row in messages if isinstance(row, dict)
    ):
        return "disclosed"
    if capture.get("history_start_visible") is True:
        return "not_disclosed"
    return "unknown"


def _same_context(fresh: ConversationView, capture: dict[str, Any]) -> bool:
    """比较有序业务消息和说话方，忽略平台提示行以防显示变化误判会话变化。"""

    saved = [(row.get("id"), row.get("direction"), row.get("type"), row.get("content"))
             for row in capture.get("messages", [])
             if row.get("direction") != MessageDirection.SYSTEM.value]
    current = [(m.message_id, m.direction.value, m.type.value, m.content)
               for m in fresh.messages if m.direction != MessageDirection.SYSTEM]
    return bool(saved) and current == saved


def _fresh_target(actions: BossActions, ref: ConversationRef, capture: dict[str, Any],
                  message_key: str, ctx: RunContext) -> bool:
    """发送前复核当前会话仍是模型作决定时的同一聊天上下文。

    ref 仅保持调用方签名兼容，不参与比较：列表行的联系人/公司/职位/稳定 ID
    不再作为未读回复的发送前置条件，同一会话由目标消息键相同且有序消息
    上下文未变化来证明。
    """

    fresh = actions.read_conversation(timeout_s=_timeout(ctx))
    return message_key == capture.get("target_message_key") and _same_context(fresh, capture)


def _previous_decision(previous: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """提取跨运行保存的策略与回复草稿，不重新询问模型。"""

    payload = previous.get("payload", {})
    params = payload.get("parameters", {})
    if not isinstance(params, dict):
        raise RecordError("hr_decision_record_invalid")
    text = payload.get("reply_text")
    if text is not None and (not isinstance(text, str) or not text):
        raise RecordError("hr_decision_record_invalid")
    return params, text


def _decision_record(
    *, message_key: str, authorized: bool, parameters: dict[str, Any], reply_text: str | None,
) -> WorkflowDecision:
    """把语义输出转为独立于模型的工作流审计决定。"""

    return WorkflowDecision(
        action="send_text" if reply_text else "record_decision",
        authorized=authorized,
        parameters={"message_key": message_key, **parameters},
        reason="hr_intent_and_reply_strategy",
    )


def _task_record(
    message_key: str,
    question: str,
    parameters: dict[str, Any],
    suggested_reply: str | None,
) -> dict[str, Any]:
    """生成仅供九表待办记录使用的原问题、依据和后续处理信息。"""

    return {
        "message_key": message_key,
        "original_question": question,
        "evidence": [{"message_key": key}
                     for key in parameters.get("evidence_message_keys", [message_key])],
        "intent": parameters.get("intent", "uncertain"),
        "sub_intents": parameters.get("sub_intents", []),
        "reason_codes": parameters.get("human_reason_codes", ["other_review_required"]),
        "missing_fact_keys": parameters.get("missing_fact_keys", []),
        "suggested_reply": suggested_reply,
    }


def _model_result(
    view: ConversationView,
    profile: Profile,
    settings: Settings,
    message_key: str,
    disclosure_status: str,
    *,
    transport: Callable[..., Any] | None,
    prompt_dir: str | None,
    decision_adapter: DecisionAdapter,
    message_origins: dict[str, str] | None = None,
    job_context: dict[str, str | None] | None = None,
) -> tuple[dict[str, Any], str | None]:
    """调用 HR 决策适配器并将公开合同整理为可审计字段。"""

    result = decision_adapter(
        view, profile, settings, disclosure_status=disclosure_status,
        target_message_key=message_key, transport=transport, prompt_dir=prompt_dir,
        message_origins=message_origins, job_context=job_context,
    )
    if not result.valid:
        return ({
            "intent": "uncertain",
            "response_mode": "human_review",
            "human_reason_codes": ["other_review_required"],
            "sub_intents": [],
            "evidence_message_keys": [],
            "used_fact_keys": [],
            "missing_fact_keys": [],
            "todo_required": True,
            "model_error_code": result.error_code or "decision_unavailable",
            "profile_revision": profile.source.revision,
            "prompt_version": "",
            "prompt_sha256": "",
        }, None)
    decision: HrDecision = result.decision
    return ({
        "intent": decision.intent,
        "response_mode": decision.response_mode,
        "human_reason_codes": list(decision.human_reason_codes),
        "sub_intents": list(decision.sub_intents),
        "evidence_message_keys": [item.message_key for item in decision.evidence],
        "used_fact_keys": list(decision.used_fact_keys),
        "missing_fact_keys": list(decision.missing_fact_keys),
        "todo_required": decision.todo_required or decision.response_mode == "decision_pending",
        "profile_revision": decision.profile_revision,
        "prompt_version": decision.prompt_version,
        "prompt_sha256": decision.prompt_sha256,
    }, decision.reply_text or None)


def _outbound_record(ctx: RunContext, conversation_key: str, message_key: str,
                     reply_text: str) -> HRMessage:
    """为 B2 已核验的唯一新增文本建立稳定九表消息键。"""

    digest = hashlib.sha256(f"{ctx.operation_id}:{message_key}".encode()).hexdigest()
    return HRMessage(
        message_key=f"boss:unread:outbound:{digest}",
        conversation_key=conversation_key,
        platform="boss",
        direction="outbound",
        message_type="text",
        content=reply_text,
        classification="new_outbound_verified",
        reason_code="unread_hr_reply_verified",
        observed_at=ctx.now_local(),
    )


def _process_capture(
    ctx: RunContext,
    actions: BossActions,
    ref: ConversationRef,
    capture: dict[str, Any],
    profile: Profile,
    settings: Settings,
    *,
    authorize_replies: bool,
    keyboard_package: str,
    transport: Callable[..., Any] | None,
    prompt_dir: str | None,
    decision_adapter: DecisionAdapter,
    holding_adapter: HoldingAdapter,
    counts: dict[str, int],
    checkpoint: CheckpointStore | None = None,
) -> str:
    """处理最后一段未回复入站，先持久化决定与待办，再执行授权回复。"""

    def mark(stage: str, **fields: Any) -> None:
        """在模型、预留和发送等副作用边界写入最新断点。"""

        if checkpoint is not None:
            checkpoint.update(stage, target=target_payload(ref), **fields)

    mark("decision_ready", observation_key=capture.get("observation_key"),
         conversation_key=capture.get("conversation_key"),
         capture_key=capture.get("capture_key"),
         pending_decision_id=capture.get("decision_id"),
         last_confirmed_action="capture_complete")
    if capture.get("result") == "already_answered":
        counts["no_reply"] += 1
        return "done"
    if capture.get("result") != "performed":
        return "needs_review"
    keys = capture.get("inbound_keys", [])
    if not keys or not capture.get("conversation_key"):
        return "needs_review"
    view = _capture_view(capture, ref)
    message_key = keys[-1]
    for earlier_key in keys[:-1]:
        earlier = records.hr_evidence(ctx.connection, earlier_key)
        _, created = records.save_hr_followup(ctx, earlier_key, {
            "message_key": earlier_key,
            "original_question": earlier["content"],
            "evidence": [{"message_key": earlier_key}],
            "intent": "uncertain",
            "sub_intents": [],
            "reason_codes": ["other_review_required"],
            "missing_fact_keys": [],
            "suggested_reply": None,
            "reason": "earlier_inbound_in_unanswered_segment",
        })
        counts["human_tasks_created"] += int(created)
    evidence = records.hr_evidence(ctx.connection, message_key)
    if records.hr_reply_state(ctx.connection, message_key) == "performed":
        return "done"
    previous = records.previous_hr_decision(ctx.connection, message_key)
    if previous is None:
        parameters, decision_text = _model_result(
            view, profile, settings, message_key, _disclosure_status(capture, profile),
            transport=transport, prompt_dir=prompt_dir, decision_adapter=decision_adapter,
        )
    else:
        parameters, decision_text = _previous_decision(previous)

    mode = parameters.get("response_mode")
    reason_codes = parameters.get("human_reason_codes") or ["other_review_required"]
    if not isinstance(reason_codes, list) or not all(isinstance(code, str) for code in reason_codes):
        raise RecordError("hr_decision_record_invalid")
    if mode not in {"draft", "none", "human_review", "intent_and_todo_only", "decision_pending"}:
        raise RecordError("hr_response_mode_invalid")

    reply_text: str | None = None
    if mode == "draft":
        reply_text = decision_text
    elif mode in {"human_review", "intent_and_todo_only"} and authorize_replies:
        holding = holding_adapter(
            profile, message_key, reason_codes, settings, transport=transport, prompt_dir=prompt_dir,
        )
        if holding.valid:
            reply_text = holding.text
            parameters = {**parameters, "holding_fallback": bool(holding.used_fallback)}
        else:
            parameters = {**parameters, "holding_error_code": holding.error_code or "holding_unavailable"}

    authorized = bool(authorize_replies and reply_text and mode != "decision_pending")
    audit = _decision_record(
        message_key=message_key,
        authorized=authorized,
        parameters=parameters,
        reply_text=reply_text,
    )
    records.save_hr_decision(ctx, message_key, audit, reply_text)
    counts["decisions"] += 1
    mark("decision_saved", pending_decision_id=capture.get("decision_id"),
         last_confirmed_action="decision_saved")

    needs_task = parameters.get("todo_required") is True or mode in {
        "human_review", "intent_and_todo_only", "decision_pending",
    }
    if needs_task:
        task = _task_record(
            message_key,
            evidence["content"],
            parameters,
            decision_text if mode in {"human_review", "decision_pending"} else None,
        )
        _, created = records.save_hr_followup(ctx, message_key, task)
        counts["human_tasks_created"] += int(created)

    if mode in {"none", "decision_pending"}:
        return "done"
    if not authorize_replies:
        return "authorization_missing" if mode in {
            "draft", "human_review", "intent_and_todo_only",
        } else "done"
    if not reply_text:
        return "not_performed" if needs_task else "done"
    mark("freshness_check_started", last_confirmed_action="freshness_check_started")
    if not _fresh_target(actions, ref, capture, message_key, ctx):
        mark("freshness_changed", last_confirmed_action="freshness_changed",
             side_effect_state="not_performed")
        return "freshness_changed"

    reply_decision = records.previous_hr_decision(ctx.connection, message_key)
    if reply_decision is None:
        raise RecordError("hr_decision_record_missing")
    reply_decision_id, reserved = records.reserve_hr_reply(ctx, message_key, int(reply_decision["id"]))
    if not reserved:
        return "unknown"
    mark("reply_reserved", last_confirmed_action="reply_reserved",
         side_effect_state="reserved")
    try:
        replace_draft_sha256 = ()
        conversation_key = capture.get("conversation_key") if isinstance(capture, dict) else None
        if isinstance(conversation_key, str) and ctx.connection is not None:
            try:
                replace_draft_sha256 = records.known_auto_draft_hashes(
                    ctx.connection, conversation_key,
                )
            except records.RecordError:
                replace_draft_sha256 = ()
        send_result: SendTextResult = actions.send_text(
            ref,
            reply_text,
            keyboard_package=keyboard_package,
            timeout_s=_timeout(ctx),
            # 未读回复不按列表身份拦截：同一会话已由 _fresh_target 的
            # 发送前上下文一致（目标消息键 + 有序消息序列）证明。
            verify_identity=False,
            replace_verified_draft_sha256=replace_draft_sha256,
        )
    except BossActionError as error:
        action_result = "unknown" if error.effect_may_have_occurred else "not_performed"
        records.record_hr_reply_result(ctx, reply_decision_id, action_result)
        counts["input_method_restore_failed"] += 1
        mark("reply_result", last_confirmed_action="reply_action",
             side_effect_state=action_result)
        return "unknown" if action_result == "unknown" else "not_performed"
    if send_result.status == "performed" and send_result.new_outbound_messages == 1:
        outbound = _outbound_record(ctx, capture["conversation_key"], message_key, reply_text)
        records.record_hr_reply_result(ctx, reply_decision_id, "sent", outbound_message=outbound)
        counts["replies_sent"] += 1
        counts["holding_sent"] += int(mode in {"human_review", "intent_and_todo_only"})
        counts["input_method_restored"] += int(send_result.input_method_restore == "restored")
        counts["input_method_restore_failed"] += int(send_result.input_method_restore != "restored")
        mark("reply_result", last_confirmed_action="reply_sent",
             side_effect_state="sent")
        return "done"
    result_name = "not_performed" if send_result.status in {"not_performed", "failed"} else "unknown"
    records.record_hr_reply_result(ctx, reply_decision_id, result_name)
    counts["input_method_restored"] += int(send_result.input_method_restore == "restored")
    counts["input_method_restore_failed"] += int(
        send_result.input_method_restore not in {"restored", "not_needed"}
    )
    mark("reply_result", last_confirmed_action="reply_action",
         side_effect_state=result_name)
    return "not_performed" if result_name == "not_performed" else "unknown"


def _pending_target(pending: dict[str, Any]) -> ConversationRef | None:
    """从 pending 发现中读取唯一目标身份，缺失或畸形时不猜测。"""

    try:
        value = json.loads(pending.get("decision_value") or "")
    except (TypeError, ValueError):
        return None
    observation = value.get("observation") if isinstance(value, dict) else None
    ref_data = observation.get("ref") if isinstance(observation, dict) else None
    if not isinstance(ref_data, dict):
        return None
    try:
        return ConversationRef.from_payload(ref_data)
    except TypeError:
        return None


def _open_messages_with_recovery(
    ctx: RunContext,
    actions: BossActions,
    ui_recovery: UnreadRecovery,
    target: ConversationRef | None,
    *,
    before: tuple[PageState, str | None] | None = None,
) -> PageState:
    """进入消息页；DIALOG 异常按当前是否有待续接目标做一次有界恢复。"""

    def recover(page: PageState, reason: str) -> PageState:
        """只接受消息页或（有待续接目标时的）当前聊天页。"""

        accepted = (PageKind.MESSAGES, PageKind.CHAT) if target is not None else (
            PageKind.MESSAGES,
        )
        outcome = ui_recovery.recover(
            expected_page=PageKind.MESSAGES,
            accepted_pages=accepted,
            target=target,
            stage="open_messages",
            reason=reason,
        )
        if not outcome.recovered or outcome.page is None:
            raise _UnreadWorkflowPause(
                outcome.reason or "messages_navigation_unconfirmed",
                outcome.page.kind if outcome.page is not None else page.kind,
            )
        return outcome.page

    try:
        page = actions.open_messages(timeout_s=_timeout(ctx), before=before)
    except BossActionError as error:
        if error.page is not None and error.page.kind == PageKind.DIALOG:
            return recover(error.page, error.reason)
        raise
    if page.kind == PageKind.DIALOG:
        return recover(page, "dialog_on_messages_entry")
    return page


def _page_is_list(page: Any) -> bool:
    """判断当前返回值是否已是会话列表页，避免对聊天页读取筛选字段。"""

    return hasattr(page, "items") and hasattr(page, "filter_active")


def run_unread_message_batch(
    ctx: RunContext,
    actions: BossActions,
    *,
    settings: Settings,
    profile: Profile | None,
    authorize_replies: bool,
    keyboard_package: str,
    transport: Callable[..., Any] | None = None,
    prompt_dir: str | None = None,
    decision_adapter: DecisionAdapter | None = None,
    holding_adapter: HoldingAdapter | None = None,
    max_conversations: int | None = None,
    recovery_dir: str | Path | None = None,
    recovery_budget: int = 2,
    authorize_resume: bool = False,
    authorize_wechat: bool = False,
    authorize_phone: bool = False,
    authorize_delete_rejected: bool = False,
    max_seconds: int | None = None,
) -> dict[str, Any]:
    """进入未读 HR 正式 LangGraph；旧业务循环已由图节点和条件边替代。"""

    from .unread_graph import run_unread_graph

    return run_unread_graph(
        ctx.connection,
        ctx=ctx,
        actions=actions,
        settings=settings,
        profile=profile,
        business_db_path=settings.db_path,
        authorize_replies=authorize_replies,
        authorize_resume=authorize_resume,
        authorize_wechat=authorize_wechat,
        authorize_phone=authorize_phone,
        authorize_delete_rejected=authorize_delete_rejected,
        keyboard_package=keyboard_package,
        transport=transport,
        prompt_dir=prompt_dir,
        decision_adapter=decision_adapter,
        holding_adapter=holding_adapter,
        max_conversations=max_conversations,
        recovery_dir=recovery_dir,
        recovery_budget=recovery_budget,
        max_seconds=ctx.max_seconds if max_seconds is None else max_seconds,
    )


__all__ = ["run_unread_message_batch"]
