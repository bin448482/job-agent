"""发送本地 Inbox 的会话级人工回复并审计核验结果。"""

from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json
import time
from typing import Any, Literal

from actions.boss import BossActions
from actions.boss.messages import (
    ConversationRef,
    MessageDirection,
    _view_from_xml,
    chat_input_is_empty,
    send_text,
)
from actions.boss.types import BossActionError
from database.queries import (
    get_inbox_item, has_unresolved_inbox_send, pending_followups_for_conversation,
    recorded_history_messages, recorded_outbound_messages,
    recorded_top_action_context,
)
from workflows.boss.inbox_verify import (
    InboxVerifyInput, KnownOutboundMessage, SentReplyAnchor, TopActionContext,
    _outbound_view_status, _prove_latest_tail, known_outbound_from_rows,
    local_history_from_rows, run_inbox_verify, top_action_context_from_record,
)
from workflows.boss.unread_capture import outbound_message_key_for_view
from workflows.context import RunContext
from workflows.records import (
    HR_WORKFLOW_ID,
    RecordError,
    VerifiedOutbound,
    _valid_sha256_digest,
    confirm_hr_followup_reply_not_sent,
    confirm_hr_followup_reply_sent,
    known_auto_draft_hashes,
    mark_followup_superseded,
    record_hr_followup_reply_result,
    reserve_hr_followup_reply,
    resolve_hr_followup,
)


@dataclass(frozen=True)
class InboxReplyInput:
    """保存 CLI 选中的待办、设备和未经改写的回复文本。"""

    item_id: str
    conversation_key: str
    message_key: str
    followup_ids: tuple[int, ...]
    contact_name: str
    company: str | None
    preview_hash: str | None
    serial: str
    operation_id: str
    text: str
    job: str | None = None
    confirmed_replace_draft: bool = False

    def __post_init__(self) -> None:
        """拒绝不完整身份、待办 ID、空白回复或非布尔草稿确认。"""

        if any(not isinstance(value, str) or not value.strip() for value in (
            self.item_id, self.conversation_key, self.message_key,
            self.contact_name, self.serial, self.operation_id,
        )):
            raise ValueError("inbox_reply_input_invalid")
        if self.company is not None and not isinstance(self.company, str):
            raise ValueError("inbox_reply_company_invalid")
        if self.preview_hash is not None and not isinstance(self.preview_hash, str):
            raise ValueError("inbox_reply_preview_hash_invalid")
        if self.job is not None and not isinstance(self.job, str):
            raise ValueError("inbox_reply_job_invalid")
        if not isinstance(self.text, str) or not self.text.strip():
            raise ValueError("inbox_reply_text_invalid")
        if type(self.confirmed_replace_draft) is not bool:
            raise ValueError("inbox_reply_confirmed_replace_draft_invalid")
        if (not isinstance(self.followup_ids, tuple)
                or any(type(value) is not int or value < 1 for value in self.followup_ids)
                or len(set(self.followup_ids)) != len(self.followup_ids)):
            raise ValueError("inbox_reply_followup_ids_invalid")


@dataclass(frozen=True)
class InboxReplyResult:
    """返回脱敏发送状态、审计键和本次待办关闭计数。"""

    status: Literal["sent", "unknown", "not_performed", "blocked"]
    reason_code: str | None
    operation_id: str
    reply_decision_id: int | None = None
    outbound_message_key: str | None = None
    answered_count: int = 0
    superseded_count: int = 0
    filter_restore: str = "not_needed"


def _result(
    request: InboxReplyInput,
    status: Literal["sent", "unknown", "not_performed", "blocked"],
    reason: str | None,
    *,
    decision_id: int | None = None,
    outbound_key: str | None = None,
    answered: int = 0,
    superseded: int = 0,
    filter_restore: str = "not_needed",
) -> InboxReplyResult:
    """集中组装不包含正文与路径的 CLI 结果。"""

    return InboxReplyResult(
        status, reason, request.operation_id, decision_id, outbound_key,
        answered, superseded, filter_restore,
    )


def _restore_deferred_filter(
    actions: BossActions, verified: Any, *, deadline: float,
) -> str:
    """Inbox reply 延迟恢复：已知原模式则回列表显式恢复并确认，未知保持未筛选。"""

    if not getattr(verified, "filter_cleared", False):
        return verified.filter_restore
    mode = verified.original_filter_mode
    if mode is None:
        return "not_restored_original_mode_unknown"
    try:
        actions.return_to(
            "messages", timeout_s=max(0.0, deadline - time.monotonic()),
        )
        restored = actions.set_conversation_filter(
            mode, timeout_s=max(0.0, deadline - time.monotonic()),
        )
    except BossActionError:
        return "failed"
    return "restored" if getattr(restored, "filter_active", None) is True else "failed"


def _close_external_reply(
    ctx: RunContext,
    pending: list[dict],
    latest_key: str,
    outbound_keys: list[str],
) -> tuple[int, int]:
    """将核验发现的手机手动答复审计为已答，并关闭更早片段。"""

    answered = superseded = 0
    for followup in pending:
        if followup["message_key"] == latest_key:
            answered += int(resolve_hr_followup(
                ctx, followup["followup_id"], result="answered",
                note="verified_external_outbound:" + ",".join(outbound_keys),
                external_outbound_keys=tuple(outbound_keys),
            ))
        else:
            superseded += int(mark_followup_superseded(
                ctx, followup["followup_id"], reason="newer_inbound_replied",
            ))
    return answered, superseded


def _verified_outbound_from_view(
    view: Any,
    request: InboxReplyInput,
    *,
    ref: ConversationRef,
    ctx: RunContext,
    known_outbound_keys: frozenset[str],
    known_outbound_messages: tuple[KnownOutboundMessage, ...],
    top_action_context: TopActionContext | None,
    allow_recorded_tail: bool = False,
) -> VerifiedOutbound | None:
    """从已读取视口中识别唯一新增原文出站证据。

    ``allow_recorded_tail`` 仅用于 send_text 自身已机械核验过的最终视图：
    该视图末条即本轮唯一新增出站，不再被同文旧库内记录的内容对齐吞掉。
    """

    outbound_status = _outbound_view_status(
        list(view.messages), ref=ref, conversation_key=request.conversation_key,
        known_outbound_keys=known_outbound_keys,
        known_outbound_messages=known_outbound_messages,
        top_action_context=top_action_context,
    )
    matches: list[tuple[str, int]] = []
    for index, message in enumerate(view.messages):
        if (message.direction != MessageDirection.OUTBOUND
                or message.type.value != "text" or message.content != request.text):
            continue
        message_key, recorded = outbound_status.get(index, (None, False))
        if recorded:
            continue
        if message_key is None:
            return None
        matches.append((message_key, index))
    if len(matches) == 1:
        message_key, _index = matches[0]
    elif allow_recorded_tail and view.messages:
        # send_text 已证明新增出站在末条；若旧同文记录的内容对齐误吞了新消息，
        # 只接受末条同文且派生键未被库内显式占用的出站，避免重复键冲突。
        tail_index = len(view.messages) - 1
        tail = view.messages[tail_index]
        if (tail.direction != MessageDirection.OUTBOUND
                or tail.type.value != "text" or tail.content != request.text):
            return None
        tail_key = outbound_message_key_for_view(
            ref, request.conversation_key, list(view.messages), tail_index,
        )
        if (not isinstance(tail_key, str) or not tail_key.strip()
                or tail_key in known_outbound_keys):
            return None
        message_key = tail_key
    else:
        return None
    return VerifiedOutbound(
        message_key=message_key,
        conversation_key=request.conversation_key,
        platform="boss",
        direction="outbound",
        message_type="text",
        content=request.text,
        observed_at=ctx.now_local(),
        classification="new_outbound_verified",
    )


def _verified_outbound(
    actions: BossActions,
    request: InboxReplyInput,
    *,
    deadline: float,
    ctx: RunContext,
    known_outbound_keys: frozenset[str] = frozenset(),
    known_outbound_messages: tuple[KnownOutboundMessage, ...] = (),
    top_action_context: TopActionContext | None = None,
    verified_send_xml: str | None = None,
    verified_send_page: Any | None = None,
) -> VerifiedOutbound | None:
    """重读发送后的聊天，只接受视口内唯一新增的原文出站。

    实机 IME 恢复后的 fresh reread 可能因尾部证明/输入法布局或同文旧记录
    对齐而暂时得不到证据；当 send_text 已返回 performed 时，其最终视图
    已完成唯一新增出站机械核验，可作为只读兜底证据，不重放任何设备动作。
    """

    ref = ConversationRef(
        message_id=request.preview_hash, contact=request.contact_name,
        company=request.company, job=request.job,
    )
    try:
        view = actions.read_conversation(
            timeout_s=max(0.0, deadline - time.monotonic()), expected_ref=ref,
        )
        if view.latest_tail_visible is not True:
            # 与核对同一尾部证明：真机无 XML 尾部标记时以下滚签名不变补足。
            view, proved = _prove_latest_tail(actions, view, deadline=deadline, ref=ref)
            if not proved:
                view = None
    except BossActionError:
        view = None
    if view is not None and view.ui_xml is not None and not chat_input_is_empty(view.ui_xml):
        # 发送后核对不得把残留在输入框的新草稿当作已发送证据；不自动清空未知草稿。
        view = None
    if view is not None:
        evidence = _verified_outbound_from_view(
            view, request, ref=ref, ctx=ctx,
            known_outbound_keys=known_outbound_keys,
            known_outbound_messages=known_outbound_messages,
            top_action_context=top_action_context,
        )
        if evidence is not None:
            return evidence
    if (isinstance(verified_send_xml, str) and verified_send_xml
            and verified_send_page is not None):
        try:
            send_view = _view_from_xml(verified_send_page, verified_send_xml, ref)
        except Exception:
            return None
        return _verified_outbound_from_view(
            send_view, request, ref=ref, ctx=ctx,
            known_outbound_keys=known_outbound_keys,
            known_outbound_messages=known_outbound_messages,
            top_action_context=top_action_context,
            allow_recorded_tail=True,
        )
    return None


def run_inbox_reply(
    request: InboxReplyInput,
    *,
    ctx: RunContext,
    actions: BossActions,
    keyboard_package: str,
    timeout_s: float = 90.0,
) -> InboxReplyResult:
    """重新核对会话后至多发送一次；设备 serial 锁由 CLI 公共 dispatch 持有。"""

    if not isinstance(request, InboxReplyInput):
        raise ValueError("inbox_reply_input_invalid")
    if not isinstance(ctx, RunContext) or ctx.operation_id != request.operation_id:
        raise ValueError("inbox_reply_context_invalid")
    if getattr(actions.device, "serial", None) != request.serial:
        raise ValueError("inbox_reply_serial_mismatch")
    if not isinstance(keyboard_package, str) or not keyboard_package.strip():
        raise ValueError("inbox_reply_keyboard_package_invalid")
    if type(timeout_s) not in (int, float) or timeout_s <= 0:
        raise ValueError("inbox_reply_timeout_invalid")

    item = get_inbox_item(ctx.connection, request.item_id)
    if (item is None or item["conversation_key"] != request.conversation_key
            or item["contact_name"] != request.contact_name
            or item["company"] != request.company):
        return _result(request, "not_performed", "inbox_item_changed")
    pending = pending_followups_for_conversation(ctx.connection, request.conversation_key)
    # 手动回复面向整个会话：pending 待办只用于发送成功后统一收尾，不要求回复绑定特定入站。
    target = next((row for row in pending if row["message_key"] == request.message_key), None)
    if has_unresolved_inbox_send(ctx.connection, request.conversation_key):
        return _result(request, "blocked", "hr_followup_reply_unresolved")

    known_outbound, known_outbound_messages = known_outbound_from_rows(
        recorded_outbound_messages(ctx.connection, request.conversation_key),
    )
    top_action_context = top_action_context_from_record(
        recorded_top_action_context(ctx.connection, request.conversation_key),
    )
    verify_request = InboxVerifyInput(
        item_id=request.item_id,
        conversation_key=request.conversation_key,
        message_key=request.message_key,
        followup_id=target["followup_id"] if target is not None else 0,
        contact_name=request.contact_name,
        company=request.company,
        preview_hash=request.preview_hash,
        serial=request.serial,
        operation_id=request.operation_id,
        job=request.job,
    )
    deadline = time.monotonic() + float(timeout_s)
    restore_state = "not_needed"
    observed_draft_sha256: str | None = None
    try:
        verified = run_inbox_verify(
            verify_request, actions=actions,
            timeout_s=max(0.001, deadline - time.monotonic()),
            known_outbound_keys=known_outbound,
            known_outbound_messages=known_outbound_messages,
            top_action_context=top_action_context,
            defer_filter_restore=True,
        )
        restore_state = verified.filter_restore
        if verified.status != "verified":
            return _result(
                request, "blocked" if verified.status == "blocked" else "not_performed",
                verified.reason_code or verified.status, filter_restore=restore_state,
            )
        if request.confirmed_replace_draft:
            # 只在用户显式确认清空时记住 verify 只读观察到的草稿哈希，绝不读取或保存正文。
            observed_draft_sha256 = _valid_sha256_digest(verified.input_draft_sha256)
        restored_once = not verified.filter_cleared

        def finish_filter() -> str:
            """在发送或放弃结果确定后恢复原筛选，保留已取得的核对/发送状态。"""

            nonlocal restore_state, restored_once
            if not restored_once:
                restore_state = _restore_deferred_filter(actions, verified, deadline=deadline)
                restored_once = True
            return restore_state

        def finish_result(result: InboxReplyResult) -> InboxReplyResult:
            """附加延迟恢复后的筛选状态，不改变原状态或原因码。"""

            state = finish_filter()
            return result if state == "not_needed" else replace(
                result, filter_restore=state,
            )

        if has_unresolved_inbox_send(ctx.connection, request.conversation_key):
            finish_filter()
            return _result(
                request, "blocked", "hr_followup_reply_unresolved",
                filter_restore=restore_state,
            )
        if verified.unmatched_outbound_message_keys:
            answered, superseded = _close_external_reply(
                ctx, pending, verified.latest_inbound_message_key or "",
                verified.unmatched_outbound_message_keys,
            )
            finish_filter()
            return _result(
                request, "not_performed", "answered_external",
                answered=answered, superseded=superseded, filter_restore=restore_state,
            )
    except RecordError as error:
        return _result(request, "not_performed", error.reason)

    try:
        replace_draft_sha256 = known_auto_draft_hashes(
            ctx.connection, request.conversation_key,
        )
    except RecordError:
        replace_draft_sha256 = ()
    if observed_draft_sha256 is not None and observed_draft_sha256 not in replace_draft_sha256:
        replace_draft_sha256 = (*replace_draft_sha256, observed_draft_sha256)

    reply_sha256 = hashlib.sha256(request.text.encode("utf-8")).hexdigest()
    try:
        decision_id, created = reserve_hr_followup_reply(
            ctx, request.message_key, target["followup_id"] if target is not None else None,
            reply_sha256=reply_sha256,
            confirmed_replace_draft_sha256=observed_draft_sha256,
        )
    except RecordError as error:
        return finish_result(_result(request, "not_performed", error.reason))
    if not created:
        return finish_result(_result(
            request, "unknown", "reply_already_reserved", decision_id=decision_id,
        ))

    ref = ConversationRef(
        message_id=request.preview_hash, contact=request.contact_name,
        company=request.company, job=request.job,
    )
    latest_review = None

    def review_before_click() -> bool:
        """Repeat the read-only freshness check after exact text entry, before send."""

        nonlocal latest_review
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        latest_review = run_inbox_verify(
            verify_request, actions=actions, timeout_s=remaining,
            known_outbound_keys=known_outbound,
            known_outbound_messages=known_outbound_messages,
            freshness_only=True,
            top_action_context=top_action_context,
        )
        return (
            latest_review.status == "verified"
            and not latest_review.unmatched_outbound_message_keys
            and (
                observed_draft_sha256 is None
                or latest_review.input_draft_sha256 == reply_sha256
            )
        )

    try:
        sent = send_text(
            actions, ref, request.text, keyboard_package=keyboard_package,
            on_input_verified=review_before_click, verify_identity=False,
            replace_verified_draft_sha256=replace_draft_sha256,
            required_replace_draft_sha256=observed_draft_sha256,
            deadline=deadline, operation_id=request.operation_id,
        )
    except BossActionError as error:
        state = "unknown" if error.effect_may_have_occurred else "not_performed"
        try:
            record_hr_followup_reply_result(ctx, decision_id, state)
        except RecordError as record_error:
            return finish_result(_result(
                request, "unknown", record_error.reason, decision_id=decision_id,
            ))
        if latest_review is not None and latest_review.unmatched_outbound_message_keys:
            if has_unresolved_inbox_send(ctx.connection, request.conversation_key):
                return finish_result(_result(
                    request, "unknown" if state == "unknown" else "not_performed",
                    "hr_followup_reply_unresolved", decision_id=decision_id,
                ))
            answered, superseded = _close_external_reply(
                ctx, pending, latest_review.latest_inbound_message_key or "",
                latest_review.unmatched_outbound_message_keys,
            )
            return finish_result(_result(
                request, "not_performed", "answered_external",
                decision_id=decision_id, answered=answered, superseded=superseded,
            ))
        return finish_result(_result(
            request, "unknown" if state == "unknown" else "not_performed",
            error.reason, decision_id=decision_id,
        ))

    if sent.status != "performed":
        state = "unknown" if sent.status == "unknown" else "not_performed"
        try:
            record_hr_followup_reply_result(ctx, decision_id, state)
        except RecordError as error:
            return finish_result(_result(
                request, "unknown", error.reason, decision_id=decision_id,
            ))
        if latest_review is not None and latest_review.unmatched_outbound_message_keys:
            if has_unresolved_inbox_send(ctx.connection, request.conversation_key):
                return finish_result(_result(
                    request, "unknown" if state == "unknown" else "not_performed",
                    "hr_followup_reply_unresolved", decision_id=decision_id,
                ))
            answered, superseded = _close_external_reply(
                ctx, pending, latest_review.latest_inbound_message_key or "",
                latest_review.unmatched_outbound_message_keys,
            )
            return finish_result(_result(
                request, "not_performed", "answered_external",
                decision_id=decision_id, answered=answered, superseded=superseded,
            ))
        return finish_result(_result(
            request, state, sent.reason or state, decision_id=decision_id,
        ))

    try:
        evidence = _verified_outbound(
            actions, request, deadline=deadline, ctx=ctx,
            known_outbound_keys=known_outbound,
            known_outbound_messages=known_outbound_messages,
            top_action_context=top_action_context,
            verified_send_xml=getattr(sent, "ui_xml", None),
            verified_send_page=getattr(sent, "page", None),
        )
    except BossActionError:
        evidence = None
    if evidence is None:
        try:
            record_hr_followup_reply_result(ctx, decision_id, "unknown")
        except RecordError as error:
            return finish_result(_result(
                request, "unknown", error.reason, decision_id=decision_id,
            ))
        return finish_result(_result(
            request, "unknown", "outbound_evidence_unavailable", decision_id=decision_id,
        ))
    try:
        record_hr_followup_reply_result(ctx, decision_id, "sent", evidence=evidence)
    except RecordError as error:
        return finish_result(_result(
            request, "unknown", error.reason, decision_id=decision_id,
        ))
    answered_count = superseded_count = 0
    if pending:
        placeholders = ",".join("?" for _ in pending)
        rows = ctx.connection.execute(
            f"SELECT action_result FROM workflow_decisions WHERE id IN ({placeholders})",
            tuple(row["followup_id"] for row in pending),
        ).fetchall()
        answered_count = sum(row["action_result"] == "answered" for row in rows)
        superseded_count = sum(row["action_result"] == "superseded" for row in rows)
    return finish_result(_result(
        request, "sent", None, decision_id=decision_id,
        outbound_key=evidence.message_key, answered=answered_count,
        superseded=superseded_count,
    ))


@dataclass(frozen=True)
class InboxReconcileReplyInput:
    """保存用户显式确认、自动只读核对、回复预占身份与设备上下文。"""

    item_id: str
    conversation_key: str
    decision_id: int
    contact_name: str
    company: str | None
    preview_hash: str | None
    serial: str
    operation_id: str
    confirmed_not_sent: bool = False
    job: str | None = None
    confirmed_sent: bool = False
    auto_verify_sent: bool = False

    def __post_init__(self) -> None:
        """拒绝未显式三选一模式、不完整身份或非法决定主键。"""

        if any(not isinstance(value, str) or not value.strip() for value in (
            self.item_id, self.conversation_key, self.contact_name,
            self.serial, self.operation_id,
        )):
            raise ValueError("inbox_reconcile_reply_input_invalid")
        if type(self.decision_id) is not int or self.decision_id <= 0:
            raise ValueError("inbox_reconcile_reply_decision_id_invalid")
        if self.company is not None and not isinstance(self.company, str):
            raise ValueError("inbox_reconcile_reply_company_invalid")
        if self.preview_hash is not None and not isinstance(self.preview_hash, str):
            raise ValueError("inbox_reconcile_reply_preview_hash_invalid")
        if self.job is not None and not isinstance(self.job, str):
            raise ValueError("inbox_reconcile_reply_job_invalid")
        if (type(self.confirmed_not_sent) is not bool
                or type(self.confirmed_sent) is not bool
                or type(self.auto_verify_sent) is not bool):
            raise ValueError("inbox_reconcile_reply_confirmation_required")
        modes = int(self.confirmed_not_sent) + int(self.confirmed_sent) + int(self.auto_verify_sent)
        if modes == 0:
            raise ValueError("inbox_reconcile_reply_confirmation_required")
        if modes > 1:
            raise ValueError("inbox_reconcile_reply_confirmation_conflict")


@dataclass(frozen=True)
class InboxReconcileReplyResult:
    """返回确认未发出、确认已发送或自动只读已发送的收敛结果。"""

    status: Literal[
        "confirmed_not_sent", "confirmed_sent", "auto_verified_sent",
        "blocked", "not_performed",
    ]
    reason_code: str | None
    operation_id: str
    decision_id: int
    changed: bool = False
    filter_restore: str = "not_needed"


def _reconcile_reply_result(
    request: InboxReconcileReplyInput,
    status: Literal[
        "confirmed_not_sent", "confirmed_sent", "auto_verified_sent",
        "blocked", "not_performed",
    ],
    reason: str | None,
    *,
    changed: bool = False,
    filter_restore: str = "not_needed",
) -> InboxReconcileReplyResult:
    """集中组装不包含回复正文与证据路径的收敛结果。"""

    return InboxReconcileReplyResult(
        status, reason, request.operation_id, request.decision_id, changed,
        filter_restore,
    )


def run_inbox_reconcile_reply(
    request: InboxReconcileReplyInput,
    *,
    ctx: RunContext,
    actions: BossActions,
    timeout_s: float = 90.0,
) -> InboxReconcileReplyResult:
    """按显式确认或自动只读核对把 unknown 人工回复预占收敛为对应终态。

    未发出模式要求 verified 且不存在任何未记录人工出站；已发送模式（显式确认
    或自动只读核对）以目标入站原文与预留 `reply_sha256` 为锚点只读定位唯一
    哈希匹配出站，并证明其位于目标入站之后；自动模式另要求页面明确送达/已读
    且新增后缀无其它未记录出站。所有模式都不发送、不点击、不输入或重放，
    证据不足、身份不符或非 unknown 决定保持原记录。
    """

    if not isinstance(request, InboxReconcileReplyInput):
        raise ValueError("inbox_reconcile_reply_input_invalid")
    if not isinstance(ctx, RunContext) or ctx.operation_id != request.operation_id:
        raise ValueError("inbox_reconcile_reply_context_invalid")
    if getattr(actions.device, "serial", None) != request.serial:
        raise ValueError("inbox_reconcile_reply_serial_mismatch")
    if type(timeout_s) not in (int, float) or timeout_s <= 0:
        raise ValueError("inbox_reconcile_reply_timeout_invalid")
    mode_not_sent = request.confirmed_not_sent is True
    mode_explicit_sent = request.confirmed_sent is True
    mode_auto_sent = request.auto_verify_sent is True
    mode_sent = mode_explicit_sent or mode_auto_sent
    mode_count = int(mode_not_sent) + int(mode_explicit_sent) + int(mode_auto_sent)
    if mode_count > 1:
        return _reconcile_reply_result(
            request, "blocked", "inbox_reconcile_reply_confirmation_conflict",
        )
    if mode_count == 0:
        return _reconcile_reply_result(
            request, "blocked", "inbox_reconcile_reply_confirmation_required",
        )

    item = get_inbox_item(ctx.connection, request.item_id)
    if (item is None or item["conversation_key"] != request.conversation_key
            or item["contact_name"] != request.contact_name
            or item["company"] != request.company):
        return _reconcile_reply_result(request, "not_performed", "inbox_item_changed")

    row = ctx.connection.execute(
        """SELECT id, workflow_id, decision_type, subject_type, subject_key,
                  decision_value, action_result
             FROM workflow_decisions WHERE id = ?""",
        (request.decision_id,),
    ).fetchone()
    if (row is None or row["workflow_id"] != HR_WORKFLOW_ID
            or row["decision_type"] != "hr_followup_reply"
            or row["subject_type"] != "message"):
        return _reconcile_reply_result(
            request, "blocked", "hr_followup_reply_decision_unavailable",
        )
    try:
        payload = json.loads(row["decision_value"] or "")
    except (TypeError, ValueError):
        return _reconcile_reply_result(
            request, "blocked", "hr_followup_reply_decision_unavailable",
        )
    if not isinstance(payload, dict):
        return _reconcile_reply_result(
            request, "blocked", "hr_followup_reply_decision_unavailable",
        )
    message_key = row["subject_key"] if isinstance(row["subject_key"], str) else ""
    evidence = ctx.connection.execute(
        """SELECT conversation_key, direction, message_type, classification, content
             FROM hr_messages WHERE message_key = ?""",
        (message_key,),
    ).fetchone()
    if (not message_key or evidence is None
            or evidence["conversation_key"] != request.conversation_key
            or evidence["direction"] != "inbound"
            or evidence["message_type"] != "text"
            or evidence["classification"] != "unread_hr_evidence_v1"
            or not evidence["content"]
            or payload.get("conversation_key") != request.conversation_key
            or payload.get("message_key") != message_key):
        return _reconcile_reply_result(
            request, "blocked", "hr_followup_reply_target_mismatch",
        )
    expected_reply_sha256: str | None = None
    if mode_sent:
        if (row["action_result"] == "performed"
                and payload.get("state") == "sent"
                and payload.get("resolution") in {"confirmed_sent", "auto_verified_sent"}):
            return _reconcile_reply_result(
                request,
                "auto_verified_sent" if mode_auto_sent else "confirmed_sent",
                "already_closed", changed=False,
            )
        if row["action_result"] != "unknown" or payload.get("state") != "unknown":
            return _reconcile_reply_result(
                request, "blocked", "hr_followup_reply_not_unknown",
            )
        expected_reply_sha256 = _valid_sha256_digest(payload.get("reply_sha256"))
        if expected_reply_sha256 is None:
            return _reconcile_reply_result(
                request, "blocked", "hr_followup_reply_sha256_unavailable",
            )
    else:
        if (row["action_result"] == "not_performed"
                and payload.get("state") == "not_performed"
                and payload.get("resolution") == "confirmed_not_sent"):
            return _reconcile_reply_result(
                request, "confirmed_not_sent", None, changed=False,
            )
        if row["action_result"] != "unknown" or payload.get("state") != "unknown":
            return _reconcile_reply_result(
                request, "blocked", "hr_followup_reply_not_unknown",
            )

    known_outbound, known_outbound_messages = known_outbound_from_rows(
        recorded_outbound_messages(ctx.connection, request.conversation_key),
    )
    top_action_context = top_action_context_from_record(
        recorded_top_action_context(ctx.connection, request.conversation_key),
    )
    followup_id = payload.get("followup_id")
    verify_request = InboxVerifyInput(
        item_id=request.item_id,
        conversation_key=request.conversation_key,
        message_key=message_key,
        followup_id=followup_id if type(followup_id) is int and followup_id > 0 else 0,
        contact_name=request.contact_name,
        company=request.company,
        preview_hash=request.preview_hash,
        serial=request.serial,
        operation_id=request.operation_id,
        job=request.job,
    )
    deadline = time.monotonic() + float(timeout_s)
    verify_options: dict[str, object] = {}
    if mode_sent:
        verify_options["sent_anchor"] = SentReplyAnchor(
            target_content=evidence["content"],
            reply_sha256=expected_reply_sha256,
            require_delivery_status=mode_auto_sent,
            require_unique_unrecorded_outbound=mode_auto_sent,
        )
        verify_options["local_history"] = local_history_from_rows(
            recorded_history_messages(ctx.connection, request.conversation_key),
        )
    try:
        verified = run_inbox_verify(
            verify_request, actions=actions,
            timeout_s=max(0.001, deadline - time.monotonic()),
            known_outbound_keys=known_outbound,
            known_outbound_messages=known_outbound_messages,
            top_action_context=top_action_context,
            **verify_options,
        )
    except BossActionError as error:
        return _reconcile_reply_result(request, "blocked", error.reason)
    if verified.status != "verified":
        return _reconcile_reply_result(
            request,
            "blocked" if verified.status == "blocked" else "not_performed",
            verified.reason_code or verified.status,
            filter_restore=verified.filter_restore,
        )
    if mode_sent:
        if (verified.conversation_key != request.conversation_key
                or verified.target_message_key != message_key):
            return _reconcile_reply_result(
                request, "blocked", "hr_followup_reply_target_mismatch",
                filter_restore=verified.filter_restore,
            )
        if verified.budget_exhausted:
            return _reconcile_reply_result(
                request, "blocked", "budget_exhausted",
                filter_restore=verified.filter_restore,
            )
        if not verified.target_inbound_visible:
            return _reconcile_reply_result(
                request, "blocked", "target_message_not_visible",
                filter_restore=verified.filter_restore,
            )
        if verified.outbound_after_target_identity_unavailable:
            return _reconcile_reply_result(
                request, "blocked", "outbound_identity_unavailable",
                filter_restore=verified.filter_restore,
            )
        keys = list(verified.outbound_after_target_message_keys)
        texts = list(verified.outbound_after_target_texts)
        contents = list(verified.outbound_after_target_contents)
        if not contents and texts:
            contents = texts
        if len(keys) > 1 or len(texts) > 1 or len(contents) > 1:
            return _reconcile_reply_result(
                request, "blocked", "outbound_matches_multiple",
                filter_restore=verified.filter_restore,
            )
        if not keys:
            return _reconcile_reply_result(
                request, "blocked", "outbound_matches_zero",
                filter_restore=verified.filter_restore,
            )
        outbound_key = keys[0]
        if (not isinstance(outbound_key, str) or not outbound_key
                or outbound_key != outbound_key.strip()):
            return _reconcile_reply_result(
                request, "blocked", "outbound_identity_unavailable",
                filter_restore=verified.filter_restore,
            )
        if len(contents) != 1 or not isinstance(contents[0], str) or not contents[0]:
            return _reconcile_reply_result(
                request, "blocked", "outbound_text_mismatch",
                filter_restore=verified.filter_restore,
            )
        outbound_content = contents[0]
        if hashlib.sha256(outbound_content.encode("utf-8")).hexdigest() != expected_reply_sha256:
            return _reconcile_reply_result(
                request, "blocked", "outbound_text_mismatch",
                filter_restore=verified.filter_restore,
            )
        if any(key != outbound_key for key in verified.unmatched_outbound_message_keys):
            return _reconcile_reply_result(
                request, "blocked", "outbound_matches_multiple",
                filter_restore=verified.filter_restore,
            )
        if not verified.evidence_ref:
            return _reconcile_reply_result(
                request, "not_performed", "verification_evidence_unavailable",
                filter_restore=verified.filter_restore,
            )
        sent_evidence = VerifiedOutbound(
            message_key=outbound_key,
            conversation_key=request.conversation_key,
            platform="boss",
            direction="outbound",
            message_type="text",
            content=outbound_content,
            observed_at=ctx.now_local(),
            classification="new_outbound_verified",
        )
        sent_verification = {
            "status": "verified",
            "reason_code": (
                "auto_verified_delivered_match" if mode_auto_sent else "outbound_unique_match"
            ),
            "observed_at": ctx.now_local(),
            "evidence_ref": verified.evidence_ref,
            "scan_complete": bool(verified.scan_complete),
            "budget_exhausted": bool(verified.budget_exhausted),
            "target_inbound_visible": True,
            "outbound_message_key": outbound_key,
        }
        try:
            changed = confirm_hr_followup_reply_sent(
                ctx, request.decision_id,
                conversation_key=request.conversation_key,
                evidence=sent_evidence,
                verification=sent_verification,
                confirmed_sent=not mode_auto_sent,
                auto_verified=mode_auto_sent,
            )
        except RecordError as error:
            return _reconcile_reply_result(
                request, "blocked", error.reason, filter_restore=verified.filter_restore,
            )
        return _reconcile_reply_result(
            request,
            "auto_verified_sent" if mode_auto_sent else "confirmed_sent",
            None, changed=changed,
            filter_restore=verified.filter_restore,
        )
    if verified.unmatched_outbound_message_keys:
        return _reconcile_reply_result(
            request, "blocked", "outbound_evidence_present",
            filter_restore=verified.filter_restore,
        )
    if not verified.evidence_ref:
        return _reconcile_reply_result(
            request, "not_performed", "verification_evidence_unavailable",
            filter_restore=verified.filter_restore,
        )
    verification = {
        "status": "verified",
        "reason_code": None,
        "observed_at": ctx.now_local(),
        "evidence_ref": verified.evidence_ref,
        "scan_complete": bool(verified.scan_complete),
        "budget_exhausted": bool(verified.budget_exhausted),
        "unmatched_outbound_message_keys": [],
    }
    try:
        changed = confirm_hr_followup_reply_not_sent(
            ctx, request.decision_id,
            conversation_key=request.conversation_key,
            verification=verification,
            confirmed_not_sent=True,
            residual_draft_sha256=verified.input_draft_sha256,
        )
    except RecordError as error:
        return _reconcile_reply_result(
            request, "blocked", error.reason, filter_restore=verified.filter_restore,
        )
    return _reconcile_reply_result(
        request, "confirmed_not_sent", None, changed=changed,
        filter_restore=verified.filter_restore,
    )


__all__ = [
    "InboxReconcileReplyInput", "InboxReconcileReplyResult",
    "InboxReplyInput", "InboxReplyResult",
    "run_inbox_reconcile_reply", "run_inbox_reply",
]
