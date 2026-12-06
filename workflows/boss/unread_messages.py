"""编排 BOSS 未读 HR 的列表扫描、语义决策、待办与核验回复闭环。"""

from __future__ import annotations

import hashlib
import json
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
    SendTextResult,
)
from config.settings import Settings
from database.models import HRMessage
from workflows.context import RunContext
from workflows.decision import WorkflowDecision
from workflows.records import RecordError
from workflows import records
from doctor.runtime import diagnose_runtime_fault

from .unread_capture import capture_unread, resume_unread

if TYPE_CHECKING:
    from llm.schemas import Profile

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
) -> Any:
    """Read the current list, allowing one verified recovery for a safe read fault."""

    try:
        return actions.read_conversation_list(timeout_s=_timeout(ctx))
    except BossActionError as error:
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
            listing = actions.read_conversation_list(timeout_s=_timeout(ctx))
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


def _identity(ref: ConversationRef) -> tuple[str, ...] | None:
    """构造只使用平台 ID 或完整联系人身份的列表去重键。"""

    if ref.stable_id:
        return ("id", ref.stable_id)
    if ref.contact and ref.company and ref.job:
        return ("fields", ref.contact, ref.company, ref.job)
    return None


def _matching_pending_discovery(
    ref: ConversationRef, pending_discoveries: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Match a verified unread row to its existing pending record without opening other rows."""

    identity = _identity(ref)
    if identity is None or ref.identity_ambiguous:
        return None
    matches: list[dict[str, Any]] = []
    for pending in pending_discoveries:
        if pending.get("action_result") != "pending":
            continue
        try:
            observation = json.loads(pending["decision_value"]).get("observation", {})
            stored_ref = ConversationRef(**observation["ref"])
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            continue
        if not stored_ref.identity_ambiguous and _identity(stored_ref) == identity:
            matches.append(pending)
    return matches[0] if len(matches) == 1 else None


def _capture_view(capture: dict[str, Any], ref: ConversationRef) -> ConversationView:
    """恢复采集契约为 LLM 可读视口，并把本轮入站证据键绑定到消息。"""

    rows = capture.get("messages")
    keys = capture.get("inbound_keys")
    if not isinstance(rows, list) or not isinstance(keys, list):
        raise RecordError("captured_context_unavailable")
    last_outbound = max(
        (index for index, row in enumerate(rows)
         if isinstance(row, dict) and row.get("direction") == "outbound"),
        default=-1,
    )
    inbound_key_iter = iter(keys)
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
        message_id = row.get("id")
        if direction == MessageDirection.INBOUND and index > last_outbound:
            try:
                message_id = next(inbound_key_iter)
            except StopIteration as error:
                raise RecordError("captured_inbound_identity_invalid") from error
        if not isinstance(message_id, str) or not message_id:
            message_id = f"context:{index}"
        messages.append(Message(
            message_id=message_id,
            direction=direction,
            type=message_type,
            content=row.get("content") if isinstance(row.get("content"), str) else None,
            timestamp_text=row.get("timestamp") if isinstance(row.get("timestamp"), str) else None,
            order=index,
        ))
    try:
        next(inbound_key_iter)
        raise RecordError("captured_inbound_identity_invalid")
    except StopIteration:
        pass
    return ConversationView(
        ref=ref,
        messages=tuple(messages),
        read_scope=str(capture.get("scope") or "observed_viewports"),
        latest_tail_visible=capture.get("latest_tail_visible"),
        missing_or_truncated=tuple(capture.get("missing_or_truncated") or ()),
        context_ref=(capture.get("context_refs") or [None])[-1],
        history_start_visible=bool(capture.get("history_start_visible")),
    )


def _disclosure_status(capture: dict[str, Any], profile: Profile) -> str:
    """仅在本次采集到明确披露证据时判定历史披露状态。"""

    messages = capture.get("messages", [])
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


def _target_capture_row(capture: dict[str, Any], message_key: str) -> dict[str, Any]:
    """从采集的最后一段连续入站中定位唯一目标消息。"""

    rows = capture.get("messages", [])
    keys = capture.get("inbound_keys", [])
    last_outbound = max(
        (index for index, row in enumerate(rows)
         if isinstance(row, dict) and row.get("direction") == "outbound"),
        default=-1,
    )
    inbound = [row for index, row in enumerate(rows)
               if index > last_outbound and isinstance(row, dict)
               and row.get("direction") == "inbound"]
    if len(inbound) != len(keys):
        raise RecordError("captured_inbound_identity_invalid")
    matches = [row for key, row in zip(keys, inbound) if key == message_key]
    if len(matches) != 1:
        raise RecordError("captured_inbound_identity_invalid")
    return matches[0]


def _fresh_target(actions: BossActions, ref: ConversationRef, capture: dict[str, Any],
                  message_key: str, ctx: RunContext) -> bool:
    """发送前重读聊天并证明目标仍是最新未回复入站消息。"""

    fresh = actions.read_conversation(expected_ref=ref, timeout_s=_timeout(ctx))
    if (fresh.latest_tail_visible is not True or fresh.missing_or_truncated
            or fresh.ref is None or fresh.ref.identity_ambiguous):
        return False
    for expected, actual in ((ref.stable_id, fresh.ref.stable_id),
                             (ref.contact, fresh.ref.contact),
                             (ref.company, fresh.ref.company),
                             (ref.job, fresh.ref.job)):
        if expected is not None and expected != actual:
            return False
    visible = [message for message in fresh.messages if message.direction != MessageDirection.SYSTEM]
    if not visible or visible[-1].direction != MessageDirection.INBOUND:
        return False
    target = _target_capture_row(capture, message_key)
    latest = visible[-1]
    if target.get("id") and latest.message_id:
        return target["id"] == latest.message_id
    signature = (
        latest.direction.value,
        latest.type.value,
        latest.content,
        latest.timestamp_text,
    )
    expected_signature = (
        target.get("direction"), target.get("type"), target.get("content"), target.get("timestamp"),
    )
    equivalent = [message for message in visible if (
        message.direction.value, message.type.value, message.content, message.timestamp_text,
    ) == expected_signature]
    return signature == expected_signature and len(equivalent) == 1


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
) -> tuple[dict[str, Any], str | None]:
    """调用 HR 决策适配器并将公开合同整理为可审计字段。"""

    result = decision_adapter(
        view, profile, settings, disclosure_status=disclosure_status,
        target_message_key=message_key, transport=transport, prompt_dir=prompt_dir,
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
) -> str:
    """处理最后一段未回复入站，先持久化决定与待办，再执行授权回复。"""

    if capture.get("result") == "already_answered":
        counts["no_reply"] += 1
        return "done"
    if capture.get("result") != "performed":
        return "needs_review"
    keys = capture.get("inbound_keys", [])
    if not keys:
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
    if not _fresh_target(actions, ref, capture, message_key, ctx):
        return "freshness_changed"

    reply_decision = records.previous_hr_decision(ctx.connection, message_key)
    if reply_decision is None:
        raise RecordError("hr_decision_record_missing")
    reply_decision_id, reserved = records.reserve_hr_reply(ctx, message_key, int(reply_decision["id"]))
    if not reserved:
        return "unknown"
    try:
        send_result: SendTextResult = actions.send_text(
            ref,
            reply_text,
            keyboard_package=keyboard_package,
            timeout_s=_timeout(ctx),
        )
    except BossActionError as error:
        action_result = "unknown" if error.effect_may_have_occurred else "not_performed"
        records.record_hr_reply_result(ctx, reply_decision_id, action_result)
        counts["input_method_restore_failed"] += 1
        return "unknown" if action_result == "unknown" else "not_performed"
    if send_result.status == "performed" and send_result.new_outbound_messages == 1:
        outbound = _outbound_record(ctx, capture["conversation_key"], message_key, reply_text)
        records.record_hr_reply_result(ctx, reply_decision_id, "sent", outbound_message=outbound)
        counts["replies_sent"] += 1
        counts["holding_sent"] += int(mode in {"human_review", "intent_and_todo_only"})
        counts["input_method_restored"] += int(send_result.input_method_restore == "restored")
        counts["input_method_restore_failed"] += int(send_result.input_method_restore != "restored")
        return "done"
    result_name = "not_performed" if send_result.status in {"not_performed", "failed"} else "unknown"
    records.record_hr_reply_result(ctx, reply_decision_id, result_name)
    counts["input_method_restored"] += int(send_result.input_method_restore == "restored")
    counts["input_method_restore_failed"] += int(
        send_result.input_method_restore not in {"restored", "not_needed"}
    )
    return "not_performed" if result_name == "not_performed" else "unknown"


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
    capture_only: bool = False,
) -> dict[str, Any]:
    """扫描未读 HR，可选地只采集受限会话且跳过所有语义处理。"""

    if type(authorize_replies) is not bool:
        raise RecordError("reply_authorization_invalid")
    if type(capture_only) is not bool:
        raise RecordError("capture_mode_invalid")
    if max_conversations is not None and (
        type(max_conversations) is not int or max_conversations <= 0
    ):
        raise RecordError("max_conversations_invalid")
    if not capture_only and profile is None:
        raise RecordError("profile_required")
    if not capture_only and (decision_adapter is None or holding_adapter is None):
        from .hr_decision import decide_hr_intent, generate_holding_message

        decision_adapter = decision_adapter or decide_hr_intent
        holding_adapter = holding_adapter or generate_holding_message
    records.create_hr_operation(ctx, "boss")
    counts = {
        "discovered": 0,
        "opened": 0,
        "evidence_saved": 0,
        "decisions": 0,
        "replies_sent": 0,
        "holding_sent": 0,
        "no_reply": 0,
        "human_tasks_created": 0,
        "human_tasks_pending": 0,
        "input_method_restored": 0,
        "input_method_restore_failed": 0,
        "system_skipped": 0,
        "unknown_skipped": 0,
    }
    status, reason, final_page = "completed", None, "unknown"
    capture_count = 0
    conversation_attempts = 0

    def finish_run(
        result_status: str,
        result_reason: str | None,
        result_page: str,
        result_scope: str | None,
        result_recovery: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Finalize the operation and report the active mode and its bounded capture count."""

        payload = _finish(
            ctx, result_status, result_reason, counts, result_page, result_scope,
            result_recovery,
        )
        if capture_only or max_conversations is not None:
            payload["execution_mode"] = "capture_only" if capture_only else "decision"
            payload["conversation_limit"] = max_conversations
            payload["capture_count"] = capture_count
            if capture_only:
                payload["intent_judgment"] = "not_performed"
        return payload

    original_filter_active: bool | None = None
    filter_touched = False
    recovery: dict[str, Any] = {
        "attempts": 0,
        "events": [],
        "filter_restore": {"status": "not_required", "reason": None},
    }
    pending_replies = records.unresolved_hr_replies(ctx.connection)
    if pending_replies:
        status, reason = "paused", "unresolved_reply_requires_reconciliation"
        return finish_run(status, reason, final_page, None, recovery)
    pending_discoveries = records.unresolved_unread_discoveries(ctx.connection)
    if any(item["action_result"] == "unknown" for item in pending_discoveries):
        status, reason = "paused", "unresolved_discovery_requires_reconciliation"
        return finish_run(status, reason, final_page, None, recovery)

    try:
        page = actions.open_messages(timeout_s=_timeout(ctx))
        if page.kind != PageKind.MESSAGES:
            raise _UnreadWorkflowPause("messages_navigation_unconfirmed", page.kind)
        final_page = page.kind.value
        page = _read_message_list(ctx, actions, recovery)
        original_filter_active = page.filter_active

        handled: set[tuple[str, ...]] = set()
        for pending in (() if capture_only else pending_discoveries):
            if max_conversations is not None and conversation_attempts >= max_conversations:
                status, reason = "partial", "conversation_limit_reached"
                break
            owner = replace(ctx, operation_id=pending["operation_id"])
            conversation_attempts += 1
            capture = resume_unread(
                owner, actions, int(pending["decision_id"]), defer_completion=True,
            )
            capture_count += 1
            ref_data = json.loads(pending["decision_value"]).get("observation", {}).get("ref")
            if not isinstance(ref_data, dict):
                raise RecordError("pending_identity_unavailable")
            ref = ConversationRef(**ref_data)
            counts["opened"] += 1
            counts["evidence_saved"] += int(capture.get("evidence_saved_count", 0))
            assert profile is not None
            outcome = _process_capture(
                ctx, actions, ref, capture, profile, settings,
                authorize_replies=authorize_replies,
                keyboard_package=keyboard_package,
                transport=transport,
                prompt_dir=prompt_dir,
                decision_adapter=decision_adapter,
                holding_adapter=holding_adapter,
                counts=counts,
            )
            if outcome == "done":
                handled.add(_identity(ref) or ("pending", pending["conversation_key"]))
                if capture.get("result") == "performed":
                    records.finish_unread_discovery(
                        owner, int(pending["decision_id"]), "performed",
                        evidence_message_key=(capture.get("inbound_keys") or [None])[-1],
                        capture=capture,
                    )
                else:
                    records.finish_unread_discovery(
                        owner, int(pending["decision_id"]), capture["result"], capture=capture,
                    )
            elif outcome == "authorization_missing":
                handled.add(_identity(ref) or ("pending", pending["conversation_key"]))
            elif outcome in {"unknown", "freshness_changed", "needs_review", "paused"}:
                records.finish_unread_discovery(
                    owner, int(pending["decision_id"]), "unknown", capture=capture,
                )
                raise _UnreadWorkflowPause(f"pending_{outcome}", PageKind.CHAT)
            elif outcome == "not_performed":
                handled.add(_identity(ref) or ("pending", pending["conversation_key"]))
            page = actions.return_to("messages", timeout_s=_timeout(ctx))
            if page.kind != PageKind.MESSAGES:
                raise _UnreadWorkflowPause("return_to_messages_unconfirmed", page.kind)
            if max_conversations is not None and conversation_attempts >= max_conversations:
                raise _UnreadConversationLimit(page.kind)
            page = _read_message_list(ctx, actions, recovery)

        if original_filter_active is False:
            if page.filter_active is not False:
                raise _UnreadWorkflowPause("filter_original_state_changed", PageKind.MESSAGES)
            filter_touched = True
            page = actions.set_conversation_filter("unread", timeout_s=_timeout(ctx))
            if page.filter_active is not True or page.filter_mode != "unread":
                raise _UnreadWorkflowPause("unread_filter_unconfirmed", PageKind.MESSAGES)
        elif original_filter_active is True:
            if page.filter_active is not True:
                raise _UnreadWorkflowPause("filter_original_state_changed", PageKind.MESSAGES)
            recovery["filter_restore"] = {"status": "preserved", "reason": None}
            status, reason = "partial", "preexisting_filter_scope_limited"
        else:
            raise _UnreadWorkflowPause("filter_state_unavailable", PageKind.MESSAGES)

        seen_viewports: set[str] = set()
        observed_rows: set[tuple[str, ...]] = set()
        coverage_unproven = False
        while page.top_reached is False and ctx.remaining_seconds() > 0:
            next_page = actions.scroll_conversations("up", timeout_s=_timeout(ctx))
            if next_page.changed is not True:
                coverage_unproven = True
                break
            page = next_page
        if page.top_reached is None:
            coverage_unproven = True
        while ctx.remaining_seconds() > 0:
            if max_conversations is not None and conversation_attempts >= max_conversations:
                status, reason = "partial", "conversation_limit_reached"
                break
            candidate = next((row for row in page.items
                              if row.kind == ConversationKind.HR and row.unread is True
                              and (_identity(row.ref) not in handled)), None)
            for row in page.items:
                row_key = _identity(row.ref) or ("row", repr(row.raw_labels))
                if row_key in observed_rows:
                    continue
                observed_rows.add(row_key)
                if row.kind == ConversationKind.SYSTEM:
                    counts["system_skipped"] += 1
                elif row.kind == ConversationKind.UNKNOWN:
                    counts["unknown_skipped"] += 1
            if candidate is not None:
                identity = _identity(candidate.ref)
                if identity is None or candidate.ref.identity_ambiguous:
                    raise _UnreadWorkflowPause("conversation_identity_ambiguous", PageKind.MESSAGES)
                assert identity is not None
                conversation_attempts += 1
                if capture_only:
                    pending_match = _matching_pending_discovery(candidate.ref, pending_discoveries)
                    if pending_match is None:
                        capture_owner = ctx
                        capture = capture_unread(ctx, actions, candidate, defer_completion=True)
                        discovery_id = int(capture["decision_id"])
                    else:
                        capture_owner = replace(ctx, operation_id=pending_match["operation_id"])
                        discovery_id = int(pending_match["decision_id"])
                        capture = resume_unread(
                            capture_owner, actions, discovery_id, defer_completion=True,
                        )
                    capture_count += 1
                    counts["discovered"] += int(pending_match is None)
                    counts["opened"] += 1
                    counts["evidence_saved"] += int(capture.get("evidence_saved_count", 0))
                    capture_result = capture.get("result")
                    if capture_result not in {"performed", "already_answered", "needs_review"}:
                        raise _UnreadWorkflowPause("capture_result_unconfirmed", PageKind.CHAT)
                    records.finish_unread_discovery(
                        capture_owner, discovery_id, capture_result, capture=capture,
                        evidence_message_key=(capture.get("inbound_keys") or [None])[-1],
                    )
                    if capture_result == "needs_review":
                        raise _UnreadWorkflowPause("capture_needs_review", PageKind.CHAT)
                    handled.add(identity)
                    page = actions.return_to("messages", timeout_s=_timeout(ctx))
                    if page.kind != PageKind.MESSAGES:
                        raise _UnreadWorkflowPause("return_to_messages_unconfirmed", page.kind)
                    if max_conversations is not None and conversation_attempts >= max_conversations:
                        raise _UnreadConversationLimit(page.kind)
                    page = _read_message_list(ctx, actions, recovery)
                    continue
                capture = capture_unread(ctx, actions, candidate, defer_completion=True)
                capture_count += 1
                counts["discovered"] += 1
                counts["opened"] += 1
                counts["evidence_saved"] += int(capture.get("evidence_saved_count", 0))
                outcome = _process_capture(
                    ctx, actions, candidate.ref, capture, profile, settings,
                    authorize_replies=authorize_replies,
                    keyboard_package=keyboard_package,
                    transport=transport,
                    prompt_dir=prompt_dir,
                    decision_adapter=decision_adapter,
                    holding_adapter=holding_adapter,
                    counts=counts,
                )
                if outcome == "done":
                    handled.add(identity)
                    if capture.get("result") == "performed":
                        records.finish_unread_discovery(
                            ctx, int(capture["decision_id"]), "performed",
                            evidence_message_key=(capture.get("inbound_keys") or [None])[-1],
                            capture=capture,
                        )
                    else:
                        records.finish_unread_discovery(
                            ctx, int(capture["decision_id"]), capture["result"], capture=capture,
                        )
                elif outcome == "needs_review":
                    records.finish_unread_discovery(
                        ctx, int(capture["decision_id"]), "needs_review", capture=capture,
                    )
                    raise _UnreadWorkflowPause("capture_needs_review", PageKind.CHAT)
                elif outcome == "authorization_missing":
                    handled.add(identity)
                    status, reason = "partial", "reply_authorization_missing"
                elif outcome == "not_performed":
                    handled.add(identity)
                    status, reason = "partial", "reply_not_performed"
                else:
                    records.finish_unread_discovery(
                        ctx, int(capture["decision_id"]), "unknown", capture=capture,
                    )
                    raise _UnreadWorkflowPause(f"reply_{outcome}", PageKind.CHAT)
                page = actions.return_to("messages", timeout_s=_timeout(ctx))
                if page.kind != PageKind.MESSAGES:
                    raise _UnreadWorkflowPause("return_to_messages_unconfirmed", page.kind)
                if max_conversations is not None and conversation_attempts >= max_conversations:
                    raise _UnreadConversationLimit(page.kind)
                page = _read_message_list(ctx, actions, recovery)
                continue

            if page.bottom_reached is True:
                break
            viewport_id = page.viewport_id
            if not viewport_id or viewport_id in seen_viewports or page.bottom_reached is None:
                status = "partial"
                reason = reason or "list_coverage_unproven"
                break
            seen_viewports.add(viewport_id)
            next_page = actions.scroll_conversations("down", timeout_s=_timeout(ctx))
            if next_page.changed is not True:
                status = "partial"
                reason = reason or "list_scroll_no_progress"
                break
            page = next_page

        if coverage_unproven and status == "completed":
            status, reason = "partial", "list_top_unproven"
        if ctx.remaining_seconds() <= 0:
            status, reason = "partial", "time_budget_exhausted"
    except BossActionError as error:
        status, reason = "paused", error.reason
        final_page = error.page.kind.value if error.page else final_page
    except _UnreadWorkflowPause as error:
        status, reason, final_page = "paused", error.reason, error.page.value
    except _UnreadConversationLimit as error:
        status, reason, final_page = "partial", "conversation_limit_reached", error.page.value
    except RecordError as error:
        status, reason = "paused", error.reason
    except Exception:
        status, reason = "paused", "unread_workflow_interrupted"

    if filter_touched:
        recovery["filter_restore"] = {"status": "attempted", "reason": None}
        try:
            actions.restore_conversation_filter(
                original_active=False, timeout_s=_timeout(ctx),
            )
            recovery["filter_restore"]["status"] = "restored"
            final_page = PageKind.MESSAGES.value
        except BossActionError as error:
            recovery["filter_restore"] = {
                "status": "failed",
                "reason": error.reason,
                "effect_may_have_occurred": error.effect_may_have_occurred,
            }
            if status in {"completed", "partial"}:
                status, reason = "paused", "filter_restore_unconfirmed"
            final_page = error.page.kind.value if error.page else final_page
        except Exception as error:
            recovery["filter_restore"] = {
                "status": "failed",
                "reason": type(error).__name__,
            }
            if status in {"completed", "partial"}:
                status, reason = "paused", "filter_restore_unconfirmed"

    counts["human_tasks_pending"] = records.pending_hr_followup_count(ctx.connection)
    unresolved = len(records.unresolved_unread_discoveries(ctx.connection))
    if unresolved and status == "completed":
        status, reason = "partial", "unread_items_pending"
    return finish_run(status, reason, final_page, None, recovery)


def _finish(ctx: RunContext, status: str, reason: str | None, counts: dict[str, int],
            final_page: str, scan_scope: str | None,
            recovery: dict[str, Any] | None = None) -> dict[str, Any]:
    """原子收尾 operation 并输出不含聊天正文或模型响应的计数摘要。"""

    try:
        counts["human_tasks_pending"] = records.pending_hr_followup_count(ctx.connection)
        records.finalize_operation(
            ctx,
            status=status,
            reason=reason,
            completed=counts["replies_sent"],
            detail={"replies_sent": counts["replies_sent"],
                    "human_tasks_pending": counts["human_tasks_pending"],
                    "runtime_recovery": recovery or {
                        "attempts": 0, "events": [],
                        "filter_restore": {"status": "not_required", "reason": None},
                    }},
        )
    except Exception:
        status, reason = "paused", "operation_finalize_failed"
    return {
        "workflow": "unread_messages",
        "operation_id": ctx.operation_id,
        "status": status,
        "reason": reason,
        "scan_scope": scan_scope or ("complete" if status == "completed" else "observed_viewports"),
        "counts": counts,
        "unread_remaining": None,
        "unresolved_pending": len(records.unresolved_unread_discoveries(ctx.connection)),
        "final_page": final_page,
        "runtime_recovery": recovery or {
            "attempts": 0, "events": [],
            "filter_restore": {"status": "not_required", "reason": None},
        },
        "input_method_restore": {
            "restored": counts["input_method_restored"],
            "failed_or_unconfirmed": counts["input_method_restore_failed"],
        },
    }


__all__ = ["run_unread_message_batch"]
