"""单会话 HR 回复入口：定位→打开→读取当前视口→语义决策→视觉审核→发送一次→审计。

只处理用户显式给出的一个已保存会话：定位以当前列表视口为主，无命中时才用
``locate_conversation`` 做有时限与屏数上限的有界兜底；不补读 JD 历史、不执行
简历/微信/电话/删除。复用未读批量工作流的会话键派生、语义决策、视觉审核点和
九表 ``hr_decision``/``hr_reply`` 审计 helper，因此同一入站消息的发送幂等与批量
工作流一致。默认不发送；只有 ``authorize_replies=True`` 且决策为 ``draft`` 时
才会点一次发送。
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from actions.boss import BossActionError, BossActions, PageKind
from actions.boss.messages import (
    ConversationRef,
    MessageDirection,
    matches_conversation_ref,
)
from config.settings import Settings
from llm.schemas import Profile
from workflows import records
from workflows.context import RunContext

from .hr_decision import decide_hr_intent
from .unread_capture import _target_message_key
from .unread_messages import (
    _decision_record,
    _disclosure_status,
    _model_result,
    _outbound_record,
    _timeout,
)
from .unread_visual import VisualEvidenceStore, capture_frame, review_stage

# 结果 JSON 报告的单次阶段耗时键；典型运行应在一分钟内完成。
_PHASES = ("locate", "open", "read", "decide", "review_send", "send")
# 当前视口无命中时，用既有 locate_conversation 做有界兜底：总时长与每方向屏数上限
# 集中在此处，便于按实机表现调整。locate_conversation 自身按边界/无进展停止；这里
# 用总时限作硬边界，并用屏数上限判定是否已“到上限”。
LOCATE_FALLBACK_MAX_SECONDS = 20.0
LOCATE_FALLBACK_MAX_SCANS_PER_DIRECTION = 3
# 这些原因码表示目标不在当前列表视口（兜底仍可能找到，不直接判失败）。
_NOT_FOUND_REASONS = frozenset({"target_unavailable", "not_found"})


class _Clock:
    """按阶段累计单调时钟耗时，供单行 JSON 的 phase_timings 输出。"""

    def __init__(self) -> None:
        """初始化所有阶段计数为零。"""

        self.timings = {name: 0.0 for name in _PHASES}

    def add(self, name: str, start: float) -> float:
        """把自 ``start`` 起的耗时累加到指定阶段并返回该耗时。"""

        elapsed = max(0.0, time.monotonic() - start)
        self.timings[name] += elapsed
        return elapsed


def _locate_timeout(ctx: RunContext) -> float:
    """有界兜底的设备超时：同时受本次剩余预算与总时限约束。"""

    return max(0.001, min(ctx.remaining_seconds(), ctx.timeout_s, LOCATE_FALLBACK_MAX_SECONDS))


def _result(
    *,
    status: str,
    reason: str | None,
    response_mode: str | None,
    intent: str | None,
    conversation_key: str | None,
    action_result: str | None,
    message_key: str | None,
    timings: dict[str, float],
    locate_scans: int = 0,
) -> dict[str, Any]:
    """组装脱敏的单会话回复结果；正文与路径不进入输出。"""

    return {
        "status": status,
        "reason": reason,
        "response_mode": response_mode,
        "intent": intent,
        "conversation_key": conversation_key,
        "action_result": action_result,
        "message_key": message_key,
        "locate_scans": int(locate_scans),
        "phase_timings": {name: round(timings.get(name, 0.0), 3) for name in _PHASES},
    }


def _resolve_conversation_key(conn: sqlite3.Connection, value: str) -> str | None:
    """把会话键或 item_id 解析为已保存的 BOSS 会话键，取不到返回 None。"""

    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    row = conn.execute(
        "SELECT conversation_key FROM hr_conversations WHERE conversation_key = ? AND platform = 'boss'",
        (value,),
    ).fetchone()
    if row is not None:
        return str(row["conversation_key"])
    try:
        from database.queries import get_inbox_item

        item = get_inbox_item(conn, value)
    except Exception:
        item = None
    if isinstance(item, dict):
        key = item.get("conversation_key")
        if isinstance(key, str) and key:
            return key
    return None


def _load_saved_ref(
    conn: sqlite3.Connection, conversation_key: str,
) -> ConversationRef | None:
    """按会话键读取已保存的 ConversationRef；优先最近快照，回退会话展示字段。

    快照里的 ``ref`` 是采集时保存的真实引用（含无公司时的列表预览哈希）；没有
    快照时只回退 ``hr_conversations`` 的展示字段，不猜测或生成随机会话身份。
    """

    row = conn.execute(
        """SELECT contact_name, company, position FROM hr_conversations
           WHERE conversation_key = ? AND platform = 'boss'""",
        (conversation_key,),
    ).fetchone()
    if row is None:
        return None
    cursor = conn.execute(
        """SELECT decision_value FROM workflow_decisions
           WHERE workflow_id = ? AND decision_type = 'hr_capture'
           ORDER BY id DESC""",
        (records.HR_WORKFLOW_ID,),
    )
    for (value,) in cursor:
        try:
            payload = json.loads(value)
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict) or payload.get("conversation_key") != conversation_key:
            continue
        ref = payload.get("ref")
        if isinstance(ref, dict):
            try:
                return ConversationRef.from_payload(ref)
            except TypeError:
                pass
        break
    return ConversationRef(
        message_id=None,
        contact=row["contact_name"],
        company=row["company"],
        job=row["position"],
    )


def _target_inbound(view: Any) -> Any:
    """返回当前视口最后一条有正文的入站消息，作为本次回复锚点。"""

    inbound = [
        message for message in view.messages
        if message.direction == MessageDirection.INBOUND and message.content
    ]
    return inbound[-1] if inbound else None


def _disclosure_capture(view: Any) -> dict[str, Any]:
    """把当前视口折叠成 ``_disclosure_status`` 期望的最小快照形状。

    本入口不补读历史，因此 ``history_messages`` 恒为空；披露状态只依据当前能否
    看到披露出站或已到会话起点，与批量工作流的单视口判定一致。
    """

    return {
        "messages": [
            {"direction": message.direction.value, "content": message.content}
            for message in view.messages
        ],
        "history_messages": [],
        "history_start_visible": bool(view.history_start_visible),
    }


def _recast_frame(frame: Any, role: str, caption: str) -> Any:
    """把同一帧证据换到 send_check 需要的 before 角色，避免重复采集。"""

    from llm.visual_review import FrameInput

    return type(frame)(
        input=FrameInput(
            frame_id="f1",
            role=role,  # type: ignore[arg-type]
            caption=caption,
            source_ref=frame.input.source_ref,
            png=frame.input.png,
            foreground=frame.input.foreground,
        ),
        page=frame.page,
        reference=frame.reference,
        ui_xml=getattr(frame, "ui_xml", None),
        dimensions=getattr(frame, "dimensions", None),
    )


def _review(
    *,
    settings: Settings,
    clock: _Clock,
    stage: str,
    frames: list[Any],
    expected_package: str,
    capture_ref: str,
    ref: ConversationRef,
    transport: Any,
    prompt_dir: str | Path | None,
    observer: Any,
) -> Any:
    """执行 unread_reply 审核点的一帧审核，并把耗时计入 review_send。"""

    start = time.monotonic()
    try:
        return review_stage(
            settings=settings,
            review_point="unread_reply",
            stage=stage,
            frames=frames,
            expected_package=expected_package,
            capture_ref=capture_ref,
            target=ref,
            transport=transport,
            prompt_dir=prompt_dir,
            observer=observer,
        )
    finally:
        clock.add("review_send", start)


def run_unread_reply(
    ctx: RunContext,
    actions: BossActions,
    *,
    settings: Settings,
    profile: Profile,
    conversation: str,
    authorize_replies: bool,
    keyboard_package: str,
    transport: Any = None,
    prompt_dir: str | Path | None = None,
    evidence_root: Path | None = None,
    observer: Any = None,
) -> dict[str, Any]:
    """对单个已保存会话完成一次可授权文本回复，返回脱敏状态与阶段耗时。

    参数：
    - ``conversation``：会话键或 Inbox item_id，必须在业务库已存在。
    - ``authorize_replies``：默认关闭；未开启时即使有草稿也返回 ``not_authorized``。
    - ``transport``/``prompt_dir``/``observer``：透传给语义与视觉审核，供离线合成。

    已知限制：先在消息列表当前视口定位；无命中时用有界兜底翻页再判定，仍不补读
    历史；定位不到返回 ``not_found``。发送结果 unknown 保留现场且不重试；同一入站
    消息已有 pending/unknown/performed 回复时不重复发送。
    """

    clock = _Clock()
    conversation_key = _resolve_conversation_key(ctx.connection, conversation)
    message_key: str | None = None
    response_mode: str | None = None
    intent: str | None = None
    locate_scans = 0
    created = [False]

    def emit(
        status: str,
        reason: str | None = None,
        *,
        action_result: str | None = None,
    ) -> dict[str, Any]:
        """收尾本次运行（如已登记 operation）并返回脱敏结果。"""

        if created[0]:
            try:
                records.finalize_operation(
                    ctx,
                    status="completed" if status in {"sent", "no_reply"} else "failed",
                    reason=reason,
                    completed=int(status == "sent"),
                    detail={"counts": {"sent": int(status == "sent")}},
                )
            except (records.RecordError, sqlite3.Error):
                pass
        return _result(
            status=status,
            reason=reason,
            response_mode=response_mode,
            intent=intent,
            conversation_key=conversation_key,
            action_result=action_result,
            message_key=message_key,
            timings=clock.timings,
            locate_scans=locate_scans,
        )

    if conversation_key is None:
        return emit("not_found", "conversation_not_found")
    ref = _load_saved_ref(ctx.connection, conversation_key)
    if ref is None:
        return emit("not_found", "conversation_ref_unavailable")
    if ref.identity_ambiguous:
        return emit("blocked", "conversation_identity_ambiguous")

    # ---- locate：先看当前视口，无命中再用有界兜底翻页 ----
    start = time.monotonic()
    try:
        page = actions.inspect_page(timeout_s=_timeout(ctx))
        if page.kind != PageKind.MESSAGES:
            page = actions.open_messages(timeout_s=_timeout(ctx))
        if page.kind != PageKind.MESSAGES:
            clock.add("locate", start)
            return emit("blocked", "messages_unavailable")
        listing = actions.read_conversation_list(timeout_s=_timeout(ctx))
    except BossActionError as error:
        clock.add("locate", start)
        status = "not_found" if error.reason in _NOT_FOUND_REASONS else "blocked"
        return emit(status, error.reason)
    except records.RecordError as error:
        clock.add("locate", start)
        return emit("blocked", error.reason)
    matches = [item for item in listing.items if matches_conversation_ref(item, ref)]
    if len(matches) == 1:
        clock.add("locate", start)
    elif len(matches) > 1:
        clock.add("locate", start)
        return emit("blocked", "conversation_identity_ambiguous")
    else:
        # 当前屏无匹配：在本次剩余预算与总时限内，用既有 locate_conversation
        # 按身份向两端翻页做有界兜底；仍不补读聊天历史，也不打开其它会话。
        if ctx.remaining_seconds() <= 0:
            clock.add("locate", start)
            return emit("not_found", "budget_exhausted")
        try:
            location = actions.locate_conversation(ref, timeout_s=_locate_timeout(ctx))
        except BossActionError as error:
            clock.add("locate", start)
            reason = "budget_exhausted" if error.reason == "timeout" else "conversation_not_visible"
            return emit("not_found", reason)
        except records.RecordError:
            clock.add("locate", start)
            return emit("not_found", "conversation_not_visible")
        locate_scans = max(0, int(getattr(location, "scans", 0) or 0))
        clock.add("locate", start)
        if location.status == "ambiguous":
            return emit("blocked", "conversation_identity_ambiguous")
        if location.status != "found":
            threshold = LOCATE_FALLBACK_MAX_SCANS_PER_DIRECTION * 2
            exhausted = bool(getattr(location, "budget_exhausted", False)) or locate_scans >= threshold
            return emit("not_found", "budget_exhausted" if exhausted else "conversation_not_visible")

    # ---- open ----
    start = time.monotonic()
    try:
        actions.open_conversation(ref, timeout_s=_timeout(ctx))
    except BossActionError as error:
        clock.add("open", start)
        status = "not_found" if error.reason in _NOT_FOUND_REASONS else "blocked"
        return emit(status, error.reason)
    except records.RecordError as error:
        clock.add("open", start)
        return emit("blocked", error.reason)
    clock.add("open", start)

    # ---- read：只读当前视口，不补读历史 ----
    start = time.monotonic()
    try:
        view = actions.read_conversation(expected_ref=ref, timeout_s=_timeout(ctx))
    except BossActionError as error:
        clock.add("read", start)
        status = "not_found" if error.reason in _NOT_FOUND_REASONS else "blocked"
        return emit(status, error.reason)
    except records.RecordError as error:
        clock.add("read", start)
        return emit("blocked", error.reason)
    clock.add("read", start)

    target = _target_inbound(view)
    if target is None:
        return emit("no_reply", "no_inbound_text")
    message_key = _target_message_key(
        list(view.messages), ref=ref, conversation_key=conversation_key,
        history_start=bool(view.history_start_visible),
    )
    if message_key is None:
        return emit("blocked", "conversation_identity_unavailable")
    # 决策/审核目标用实时读取的原始消息键（message_id 或 order:<n>），与
    # hr_decision._build_messages 一致；审计与去重仍用上面的证据键 message_key。
    decision_target = target.message_id or f"order:{target.order}"

    # ---- 幂等：同一入站消息的既有回复状态 ----
    try:
        reply_state = records.hr_reply_state(ctx.connection, message_key)
    except records.RecordError as error:
        return emit("blocked", error.reason)
    if reply_state == "performed":
        return emit("sent", "already_sent", action_result="performed")
    if reply_state in {"pending", "unknown"}:
        return emit("blocked", "reply_unresolved", action_result=reply_state)

    # ---- decide ----
    start = time.monotonic()
    try:
        parameters, reply_text = _model_result(
            view, profile, settings, decision_target,
            _disclosure_status(_disclosure_capture(view), profile),
            transport=transport, prompt_dir=prompt_dir,
            decision_adapter=decide_hr_intent, observer=observer,
        )
    finally:
        clock.add("decide", start)
    mode = parameters.get("response_mode")
    response_mode = mode if isinstance(mode, str) else None
    intent = parameters.get("intent") if isinstance(parameters.get("intent"), str) else None
    sendable = mode == "draft" and isinstance(reply_text, str) and bool(reply_text.strip())
    model_error = parameters.get("model_error_code")

    # ---- 审计：有效决定写 hr_decision；发送路径失败即停止 ----
    authorized = bool(authorize_replies and sendable)
    audit_text = reply_text if sendable else None
    decision_id: int | None = None
    try:
        records.create_hr_operation(ctx, "boss")
        created[0] = True
        records.save_hr_evidence(ctx, conversation_key, message_key, target.content)
        decision_id = records.save_hr_decision(
            ctx, message_key,
            _decision_record(
                message_key=message_key, authorized=authorized,
                parameters=parameters, reply_text=audit_text,
            ),
            audit_text,
        )
    except records.RecordError as error:
        if authorized:
            return emit("blocked", error.reason)
        if not sendable:
            return emit("no_reply", model_error or None)
        return emit("not_authorized", model_error or None)

    if not sendable:
        return emit("no_reply", model_error or None)
    if not authorize_replies:
        return emit("not_authorized", None)
    if decision_id is None:
        return emit("blocked", "hr_decision_unavailable")

    try:
        reply_decision_id, reserved = records.reserve_hr_reply(ctx, message_key, decision_id)
    except records.RecordError as error:
        return emit("blocked", error.reason)
    if not reserved:
        return emit("blocked", "reservation_active")

    # ---- send：输入帧审核后点一次；发送后再做两帧审核 ----
    store = VisualEvidenceStore(
        root=evidence_root or (Path(settings.trace_log_dir).parent / "unread_reply"),
        operation_id=ctx.operation_id,
    )
    expected_package = actions.boss_package
    hook: dict[str, Any] = {"before": None, "proceed": False}

    def before_send() -> bool:
        """输入全文核验后、点击发送前采集并审核输入帧；hold 时零点发送。"""

        try:
            frame = capture_frame(
                store=store, actions=actions, timeout_s=_timeout(ctx),
                role="current", caption="回复输入后", stage="reply_current",
                expected_package=expected_package,
            )
        except (BossActionError, records.RecordError):
            return False
        try:
            review = _review(
                settings=settings, clock=clock, stage="input_check", frames=[frame],
                expected_package=expected_package, capture_ref=frame.reference, ref=ref,
                transport=transport, prompt_dir=prompt_dir, observer=observer,
            )
        except Exception:
            return False
        if review.route != "proceed":
            return False
        hook["before"] = frame
        hook["proceed"] = True
        return True

    def input_verified() -> bool:
        """兼容独立单会话入口既有的强制视觉审核，歧义已审核时不重复调用。"""

        return hook["proceed"] or before_send()

    send_error: BossActionError | None = None
    sent = None
    start = time.monotonic()
    try:
        sent = actions.send_text(
            ref, reply_text,
            keyboard_package=keyboard_package,
            timeout_s=_timeout(ctx),
            verify_identity=False,
            before_send=before_send,
            on_input_verified=input_verified,
        )
    except BossActionError as error:
        send_error = error
    finally:
        clock.add("send", start)

    if send_error is not None:
        action_result = "unknown" if send_error.effect_may_have_occurred else "not_performed"
        try:
            records.record_hr_reply_result(ctx, reply_decision_id, action_result)
        except records.RecordError as error:
            return emit("unknown", error.reason, action_result="unknown")
        if action_result == "unknown":
            return emit("unknown", send_error.reason, action_result="unknown")
        return emit("blocked", send_error.reason, action_result="not_performed")

    if sent.status == "unknown":
        try:
            records.record_hr_reply_result(ctx, reply_decision_id, "unknown")
        except records.RecordError as error:
            return emit("unknown", error.reason, action_result="unknown")
        return emit("unknown", sent.reason or "send_unknown", action_result="unknown")
    if sent.status != "performed" or sent.new_outbound_messages != 1:
        reason = sent.reason or "send_not_performed"
        try:
            records.record_hr_reply_result(ctx, reply_decision_id, "not_performed")
        except records.RecordError as error:
            return emit("blocked", error.reason, action_result="not_performed")
        return emit("blocked", reason, action_result="not_performed")

    # 发送后两帧审核：证明新增出站气泡确实是本次回复。
    before = hook.get("before")
    if before is None:
        try:
            records.record_hr_reply_result(ctx, reply_decision_id, "unknown")
        except records.RecordError as error:
            return emit("unknown", error.reason, action_result="unknown")
        return emit("unknown", "send_frame_unavailable", action_result="unknown")
    try:
        after = capture_frame(
            store=store, actions=actions, timeout_s=_timeout(ctx),
            role="after", caption="回复发送后", stage="reply_after",
            expected_package=expected_package,
        )
    except (BossActionError, records.RecordError):
        after = None
    if after is None:
        try:
            records.record_hr_reply_result(ctx, reply_decision_id, "unknown")
        except records.RecordError as error:
            return emit("unknown", error.reason, action_result="unknown")
        return emit("unknown", "send_frame_unavailable", action_result="unknown")
    try:
        review = _review(
            settings=settings, clock=clock, stage="send_check",
            frames=[_recast_frame(before, "before", "回复输入后"), after],
            expected_package=expected_package, capture_ref=after.reference, ref=ref,
            transport=transport, prompt_dir=prompt_dir, observer=observer,
        )
    except Exception:
        review = None
    if review is None or review.route != "proceed":
        try:
            records.record_hr_reply_result(ctx, reply_decision_id, "unknown")
        except records.RecordError as error:
            return emit("unknown", error.reason, action_result="unknown")
        return emit(
            "unknown",
            (review.reason if review is not None else None) or "send_check_hold",
            action_result="unknown",
        )

    try:
        records.record_hr_reply_result(
            ctx, reply_decision_id, "sent",
            outbound_message=_outbound_record(ctx, conversation_key, message_key, reply_text),
        )
    except records.RecordError as error:
        return emit("unknown", error.reason, action_result="unknown")
    return emit("sent", None, action_result="performed")


__all__ = ["run_unread_reply"]
