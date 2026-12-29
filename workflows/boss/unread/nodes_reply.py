"""实现未读 HR 图的文本回复与发送核验节点。"""

from .helpers import *
from .nodes_base import _UnreadNodeBase


def _reply_unknown_result() -> dict[str, Any]:
    """构造回复结果 unknown 时跳过会话并保留待收尾结果的新字典。"""

    return {
        "stage": "reply", "reply_state": "unknown",
        "skip_conversation": True, "pending_finish_result": "unknown",
    }


class _UnreadReplyNodes(_UnreadNodeBase):
    def _stash_return_before(
        self, state: UnreadGraphState, send_result: Any,
    ) -> None:
        """暂存发送成功后的最终聊天页面与 XML，供紧邻返回导航复用。

        原始 XML 只留在本进程运行时，不进入图状态、检查点、日志或结果 JSON。
        """

        page = getattr(send_result, "page", None)
        xml = getattr(send_result, "ui_xml", None)
        if (
            isinstance(page, PageState) and page.kind == PageKind.CHAT
            and isinstance(xml, str) and xml.strip()
        ):
            self.r.return_to_before = (
                state.get("conversation_key"), page, xml,
            )

    @_timed("reply")
    def reply(self, state: UnreadGraphState) -> dict[str, Any]:
        """按本次采集与草稿发送；用户接受忽略顶部动作期间的新消息。"""

        self.r.return_to_before = None
        owner = self.r.owner_ctx(state)
        ref = _ref_from_state(state)
        target_key = state.get("target_message_key")
        conversation_key = state.get("conversation_key")
        if ref is None or not target_key or not conversation_key:
            return {"stage": "reply", **_pause(state, "conversation_identity_unavailable", "chat")}
        # holding 恢复确认回复使用按当前 hr_reply 决策隔离的作用域租约，绝不复用
        # 同一 target_key 上旧 holding 发送的已 performed 输入/发送租约。
        holding_recovery = state.get("holding_recovery") is True
        latest_reply = records.latest_hr_reply(owner.connection, target_key)
        early_scope = (
            records.holding_recovery_reply_scope(int(latest_reply["id"]))
            if holding_recovery and latest_reply is not None else None
        )
        early_send = self._latest(REPLY_SEND_TYPE, target_key, scope=early_scope)
        needs_reconcile = False
        if early_send is not None and early_send.state == "performed":
            recorded_reply = latest_reply
            needs_reconcile = (
                recorded_reply is not None
                and recorded_reply["operation_id"] == owner.operation_id
                and recorded_reply["action_result"] == "unknown"
            )
        if early_send is not None and (
            early_send.state == "unknown" or early_send.inflight or needs_reconcile
        ):
            latest_reply = records.latest_hr_reply(owner.connection, target_key)
            if latest_reply is None or latest_reply["operation_id"] != owner.operation_id:
                return {"stage": "reply", **_pause(state, "reply_already_reserved", "chat")}
            if latest_reply["action_result"] == "performed":
                return {
                    "stage": "reply", "reply_state": "sent",
                    "pending_finish_result": "performed",
                }
            if latest_reply["action_result"] not in {"pending", "unknown"}:
                return {"stage": "reply", **_pause(state, "reply_already_reserved", "chat")}
            prior_decision = records.previous_hr_decision(owner.connection, target_key)
            prior_payload = (prior_decision or {}).get("payload") or {}
            early_text = prior_payload.get("reply_text")
            if not isinstance(early_text, str) or not early_text:
                return {"stage": "reply", **_pause(state, "reply_text_unavailable", "chat")}
            mode_hint = (prior_payload.get("parameters") or {}).get("response_mode")
            return self._recover_reply_send(
                state, owner, ref, target_key, conversation_key, early_text,
                mode_hint, int(latest_reply["id"]), early_send,
            )
        capture = records.load_hr_capture(owner.connection, state.get("capture_key") or "")
        if capture is None:
            return {"stage": "reply", **_pause(state, "captured_context_unavailable", "chat")}
        previous = records.previous_hr_decision(owner.connection, target_key)
        if previous is None:
            return {"stage": "reply", **_pause(state, "hr_decision_record_missing", "chat")}
        payload = previous.get("payload", {})
        reply_text = payload.get("reply_text")
        parameters = payload.get("parameters") or {}
        mode = parameters.get("response_mode")
        if state.get("action_confirmation_pending") and _attachment_confirmation_authorized(state):
            reason_codes = parameters.get("human_reason_codes")
            confirmation_text = (
                CONTACT_EXCHANGE_CONFIRMATION
                if isinstance(reason_codes, list)
                and reason_codes == ["contact_exchange_requires_todo"]
                else ATTACHMENT_CONTACT_CONFIRMATION
            )
            confirmation = _confirmation_reply_text(
                confirmation_text, owner.connection,
                state.get("capture_key"), self.r.profile,
            )
            if confirmation is None:
                return {"stage": "reply", **_pause(state, "reply_text_unavailable", "chat")}
            parameters = {
                **parameters, "intent": "interested", "response_mode": "draft",
                "human_reason_codes": [], "missing_fact_keys": [],
                "used_fact_keys": [], "todo_required": False,
            }
            try:
                saved_decision_id = records.save_hr_decision(
                    owner, target_key,
                    _decision_record(
                        message_key=target_key,
                        authorized=bool(self.r.authorize_replies),
                        parameters=parameters, reply_text=confirmation,
                    ),
                    confirmation,
                )
            except records.RecordError as error:
                return {"stage": "reply", **_pause(state, error.reason, "chat")}
            reply_text, mode = confirmation, "draft"
            # 发送预留必须绑定刚保存的确认决定，不能沿用原人工决定（未授权、无正文）。
            previous = {**previous, "id": saved_decision_id}
        if mode in {"human_review", "intent_and_todo_only"}:
            if isinstance(reply_text, str) and reply_text:
                reply_text = _normalize_holding_reply_before_send(
                    reply_text, owner.connection, capture, self.r.profile,
                )
        else:
            reply_text = _normalize_reply_before_send(
                reply_text, owner.connection, capture, self.r.profile,
            )
        if not isinstance(reply_text, str) or not reply_text or mode in {"none", "decision_pending"}:
            self.r.counts["no_reply"] += 1
            return {"stage": "reply", "reply_state": "no_reply", "pending_finish_result": "not_performed"}
        if not self.r.authorize_replies:
            self._mark_partial("reply_authorization_missing")
            return {
                "stage": "reply",
                "reply_state": "not_authorized",
                "finish_leave_open": True,
            }
        if (ref.identity_ambiguous or conversation_identity(ref) is None
                or capture.get("target_message_key") != target_key
                or capture.get("conversation_key") != conversation_key):
            return {"stage": "reply", **_pause(state, "reply_target_mismatch", "chat")}
        if holding_recovery and owner.connection is not None:
            try:
                # 保存前的幂等准备；若上一节点未执行而此处直接续跑，同样先失效
                # 假确认/重开误结案待办，再由 reserve 的恢复判定硬性校验。
                records.prepare_attachment_holding_recovery(owner, target_key)
            except records.RecordError as error:
                return {"stage": "reply", **_pause(state, error.reason, "chat")}
        try:
            reply_decision_id, reserved = records.reserve_hr_reply(
                owner, target_key, int(previous["id"]),
                allow_holding_recovery=holding_recovery,
            )
        except records.RecordError as error:
            return {"stage": "reply", **_pause(state, error.reason, "chat")}
        if not reserved:
            latest = records.latest_hr_reply(owner.connection, target_key)
            if latest is None or latest["operation_id"] != owner.operation_id:
                return {"stage": "reply", **_pause(state, "reply_already_reserved", "chat")}
            if latest["action_result"] in {"unknown", "performed"}:
                return {"stage": "reply", **_pause(state, "reply_already_reserved", "chat")}
            reply_decision_id = int(latest["id"])
        self._update_checkpoint(
            "reply_reserved", last_confirmed_action="reply_reserved",
            side_effect_state="reserved",
        )

        reply_scope = (
            records.holding_recovery_reply_scope(reply_decision_id)
            if holding_recovery else None
        )
        input_lease = self._latest(REPLY_INPUT_TYPE, target_key, scope=reply_scope)
        send_lease = self._latest(REPLY_SEND_TYPE, target_key, scope=reply_scope)
        if send_lease is not None and send_lease.state == "performed":
            return self._record_reply_sent(
                state, owner, target_key, conversation_key, reply_text, mode,
                reply_decision_id, send_lease,
            )
        if send_lease is not None and (send_lease.state == "unknown" or send_lease.inflight):
            return self._recover_reply_send(
                state, owner, ref, target_key, conversation_key, reply_text, mode,
                reply_decision_id, send_lease,
            )
        if send_lease is not None and send_lease.state == "not_performed":
            self._mark_partial("reply_send_not_performed")
            return {
                "stage": "reply", "reply_state": "not_performed",
                "pending_finish_result": "not_performed",
            }

        if input_lease is not None and (input_lease.state == "unknown" or input_lease.inflight):
            frame = self._capture(state, "reply", "current", "回复输入旧记录核对")
            if frame is None:
                return {"stage": "reply", **_pause(state, "reply_input_unknown", "chat")}
            observe = self._review(
                review_point="unread_reply", stage="input_check", frames=[frame],
                target=ref, label=f"reply_input_observe:{target_key}",
            )
            if observe.route != "proceed":
                return {"stage": "reply", **_pause(state, "reply_input_unknown", "chat")}
            if not self._record_graph(
                input_lease, "performed", target_key,
                {"action": "reply", "step": "input", "observed": True},
                observed=True,
            ):
                return {"stage": "reply", **_pause(state, "graph_action_record_failed", "chat")}
            input_lease = self._latest(REPLY_INPUT_TYPE, target_key, scope=reply_scope)

        if input_lease is None:
            try:
                input_lease = self._reserve(
                    REPLY_INPUT_TYPE, target_key, ref,
                    subject_type="message", subject_key=target_key,
                    scope=reply_scope,
                )
            except records.RecordError as error:
                return {"stage": "reply", **_pause(state, error.reason, "chat")}
            if input_lease.state != "performed":
                if input_lease.hold is None and input_lease.state == "reserved":
                    return {"stage": "reply", **_pause(state, "reservation_active", "chat")}
                try:
                    records.mark_graph_action_inflight(
                        self.r.ctx, input_lease.decision_id,
                        workflow_id=UNREAD_GRAPH_WORKFLOW_ID,
                        subject_key=target_key, stage="reply_input",
                    )
                except records.RecordError as error:
                    return {"stage": "reply", **_pause(state, error.reason, "chat")}
                self._update_checkpoint(
                    "reply_input_reserved", last_confirmed_action="reply_input_reserved",
                    side_effect_state="reserved",
                )

        resume_existing = bool(input_lease is not None and input_lease.state == "performed")
        if send_lease is None:
            try:
                send_lease = self._reserve(
                    REPLY_SEND_TYPE, target_key, ref,
                    subject_type="message", subject_key=target_key,
                    scope=reply_scope,
                )
            except records.RecordError as error:
                return {"stage": "reply", **_pause(state, error.reason, "chat")}
            if send_lease.state == "performed":
                return self._record_reply_sent(
                    state, owner, target_key, conversation_key, reply_text, mode,
                    reply_decision_id, send_lease,
                )
            if send_lease.hold is None and send_lease.state == "reserved":
                return {"stage": "reply", **_pause(state, "reservation_active", "chat")}

        hook: dict[str, Any] = {"before": None, "review": None, "proceed": False}

        def before_send() -> bool:
            """仅在 XML 输入核验歧义时取证并做视觉兜底。"""

            frame = self._capture(state, "reply", "current", "回复输入后")
            if frame is None:
                if input_lease is not None:
                    self._record_graph(
                        input_lease, "unknown", target_key,
                        {"action": "reply", "step": "input", "reason": "frame_unavailable"},
                        observed=False,
                    )
                return False
            review = self._review(
                review_point="unread_reply", stage="input_check", frames=[frame],
                target=ref, label=f"reply_input:{target_key}",
            )
            hook["review"] = review
            if review.route != "proceed":
                if input_lease is not None:
                    self._record_graph(
                        input_lease, "unknown", target_key,
                        {"action": "reply", "step": "input",
                         "route": review.route or review.status},
                        observed=False,
                    )
                return False
            hook["before"] = frame
            return True

        def input_verified() -> bool:
            """输入已核验：只记预留与 inflight，正常路径不取证、不调用模型。"""

            frame = hook.get("before")
            if frame is None and self._visual_mode() == "always":
                frame = self._load_saved_frame_local(state, ref)
                hook["before"] = frame
            frame_ref = frame.reference if frame is not None else state.get("capture_frame_ref")
            hook["proceed"] = True
            if input_lease is not None and not self._record_graph(
                input_lease, "performed", target_key,
                {"action": "reply", "step": "input", "frame_ref": frame_ref},
                observed=False,
            ):
                return False
            try:
                records.mark_graph_action_inflight(
                    self.r.ctx, send_lease.decision_id,
                    workflow_id=UNREAD_GRAPH_WORKFLOW_ID,
                    subject_key=target_key, stage="reply_send",
                    evidence={
                        "action": "reply", "step": "send",
                        "frame_ref": frame_ref,
                    },
                )
            except records.RecordError:
                self._set_pause("graph_action_record_failed")
                return False
            return True

        try:
            replace_draft_sha256 = records.known_auto_draft_hashes(
                owner.connection, conversation_key,
            )
        except records.RecordError:
            replace_draft_sha256 = ()
        try:
            send_result = self.r.actions.send_text(
                ref, reply_text,
                keyboard_package=self.r.keyboard_package,
                timeout_s=_timeout(self.r.ctx),
                resume_verified_draft=resume_existing,
                before_send=before_send,
                # 不再重读上下文，也不按列表/聊天页身份拦截发送（用户已接受风险）。
                verify_identity=False,
                on_input_verified=input_verified,
                replace_verified_draft_sha256=replace_draft_sha256,
            )
        except BossActionError as error:
            action_result = "unknown" if error.effect_may_have_occurred else "not_performed"
            if send_lease is not None:
                self._record_graph(
                    send_lease, "unknown" if action_result == "unknown" else "not_performed",
                    target_key, {"action": "reply", "step": "send", "reason": error.reason},
                    observed=False, device_operation_id=error.device_operation_id,
                    device_trace=trace_unavailable_marker(error),
                )
            records.record_hr_reply_result(owner, reply_decision_id, action_result)
            self.r.counts["input_method_restore_failed"] += 1
            self._update_checkpoint(
                "reply_result", last_confirmed_action="reply_action",
                side_effect_state=action_result,
            )
            if action_result == "unknown":
                self._ensure_unknown_followup(
                    conversation_key, target_key, REPLY_SEND_TYPE, "unknown_send",
                    hook.get("before").reference if hook.get("before") is not None else None,
                )
                return _reply_unknown_result()
            self._mark_partial("reply_not_performed")
            return {
                "stage": "reply", "reply_state": "not_performed",
                "pending_finish_result": "not_performed",
            }

        if send_result.status == "performed" and send_result.new_outbound_messages == 1:
            # B2 已确认唯一新增出站且整段正文一致，属结构确定的 performed 证据：
            # fallback 下跳过发送后视觉，直接记为已发送；always 仍做 send_check。
            if self._visual_skip(determinate=True):
                result = self._record_reply_sent(
                    state, owner, target_key, conversation_key, reply_text, mode,
                    reply_decision_id, send_lease,
                    frame_ref=(
                        hook["before"].reference if hook.get("before") is not None else None
                    ),
                )
                if result.get("reply_state") == "sent":
                    self._stash_return_before(state, send_result)
                return result
            after = self._capture(state, "reply", "after", "回复发送后")
            if after is None or hook.get("before") is None:
                if send_lease is not None:
                    self._record_graph(
                        send_lease, "unknown", target_key,
                        {"action": "reply", "step": "send", "reason": "send_frame_unavailable"},
                        observed=False,
                    )
                records.record_hr_reply_result(owner, reply_decision_id, "unknown")
                return {"stage": "reply", "reply_state": "unknown", **_pause(state, "reply_send_unknown", "chat")}
            review = self._review(
                review_point="unread_reply", stage="send_check",
                frames=[_recast(hook["before"], "before", "回复输入后"), after],
                target=ref, label=f"reply_send:{target_key}",
            )
            if review.route != "proceed":
                if send_lease is not None:
                    evidence = {"action": "reply", "step": "send",
                                "route": review.route or review.status}
                    if hook.get("before") is not None:
                        evidence["frame_ref"] = hook["before"].reference
                    self._record_graph(
                        send_lease, "unknown", target_key, evidence, observed=False,
                    )
                records.record_hr_reply_result(owner, reply_decision_id, "unknown")
                return {"stage": "reply", "reply_state": "unknown", **_pause(state, "reply_send_unknown", "chat")}
            result = self._record_reply_sent(
                state, owner, target_key, conversation_key, reply_text, mode,
                reply_decision_id, send_lease,
                frame_ref=(
                    hook["before"].reference if hook.get("before") is not None else None
                ),
            )
            if result.get("reply_state") == "sent":
                self._stash_return_before(state, send_result)
            return result

        if send_result.status in {"not_performed", "failed"}:
            if send_result.reason == "input_review_rejected":
                # 输入审核未放行：不发送，send 预留保持未 inflight，供后续重新判定。
                self._set_pause("reply_input_review_hold")
                return {
                    "stage": "reply", "reply_state": "input_hold",
                    **_pause(state, "reply_input_review_hold", "chat"),
                }
            if input_lease is not None and not hook["proceed"] and hook.get("review") is None:
                self._record_graph(
                    input_lease, "unknown", target_key,
                    {"action": "reply", "step": "input", "reason": send_result.reason},
                    observed=False,
                )
            if send_lease is not None:
                self._record_graph(
                    send_lease, "not_performed", target_key,
                    {"action": "reply", "step": "send", "reason": send_result.reason},
                    observed=False,
                )
            records.record_hr_reply_result(owner, reply_decision_id, "not_performed")
            self.r.counts["input_method_restored"] += int(send_result.input_method_restore == "restored")
            self.r.counts["input_method_restore_failed"] += int(
                send_result.input_method_restore not in {"restored", "not_needed"}
            )
            self._update_checkpoint(
                "reply_result", last_confirmed_action="reply_action",
                side_effect_state="not_performed",
            )
            self._mark_partial("reply_not_performed")
            return {
                "stage": "reply", "reply_state": "not_performed",
                "pending_finish_result": "not_performed",
            }

        if send_lease is not None:
            evidence = {"action": "reply", "step": "send", "reason": send_result.reason}
            if hook.get("before") is not None:
                evidence["frame_ref"] = hook["before"].reference
            self._record_graph(
                send_lease, "unknown", target_key, evidence, observed=False,
            )
        records.record_hr_reply_result(owner, reply_decision_id, "unknown")
        self.r.counts["input_method_restored"] += int(send_result.input_method_restore == "restored")
        self.r.counts["input_method_restore_failed"] += int(
            send_result.input_method_restore not in {"restored", "not_needed"}
        )
        self._update_checkpoint(
            "reply_result", last_confirmed_action="reply_action",
            side_effect_state="unknown",
        )
        return _reply_unknown_result()

    def _record_reply_sent(
        self, state: UnreadGraphState, owner: RunContext, target_key: str,
        conversation_key: str, reply_text: str, mode: str | None,
        reply_decision_id: int, send_lease: records.GraphActionLease | None,
        *, frame_ref: str | None = None,
    ) -> dict[str, Any]:
        """发送已核验：记录发送终态并写入唯一新增出站消息。"""

        if send_lease is not None and send_lease.state != "performed":
            evidence = {"action": "reply", "step": "send"}
            if isinstance(frame_ref, str) and frame_ref:
                evidence["frame_ref"] = frame_ref
            if not self._record_graph(
                send_lease, "performed", target_key, evidence,
                observed=send_lease.state == "unknown" or send_lease.inflight,
            ):
                return {"stage": "reply", **_pause(state, "graph_action_record_failed", "chat")}
        outbound = _outbound_record(
            owner, conversation_key, target_key, reply_text,
            scope=(
                records.holding_recovery_reply_scope(reply_decision_id)
                if state.get("holding_recovery") is True else None
            ),
        )
        try:
            latest = records.latest_hr_reply(owner.connection, target_key)
            if latest is not None and int(latest["id"]) == reply_decision_id and latest["action_result"] == "unknown":
                records.reconcile_hr_reply_unknown(owner, reply_decision_id, outbound)
            else:
                records.record_hr_reply_result(
                    owner, reply_decision_id, "sent", outbound_message=outbound
                )
        except records.RecordError as error:
            return {"stage": "reply", **_pause(state, error.reason, "chat")}
        self.r.counts["replies_sent"] += 1
        self.r.counts["holding_sent"] += int(mode in {"human_review", "intent_and_todo_only"})
        if state.get("holding_recovery"):
            try:
                records.reconcile_pending_followups_after_outbound(
                    owner,
                    conversation_key=outbound.conversation_key,
                    outbound_message_key=outbound.message_key,
                    outbound_observed_at=outbound.observed_at,
                )
            except records.RecordError:
                return {"stage": "reply", **_pause(
                    state, "holding_recovery_followup_record_failed", "chat")}
        self._update_checkpoint(
            "reply_result", last_confirmed_action="reply_sent",
            side_effect_state="sent",
        )
        return {
            "stage": "reply", "reply_state": "sent",
            "pending_finish_result": "performed", "response_mode": mode,
            "intent": (
                "interested" if state.get("action_confirmation_pending") and mode == "draft"
                else state.get("intent")
            ),
        }

    def _recover_reply_send(
        self, state: UnreadGraphState, owner: RunContext, ref: ConversationRef,
        target_key: str, conversation_key: str, reply_text: str, mode: str | None,
        reply_decision_id: int, send_lease: records.GraphActionLease,
    ) -> dict[str, Any]:
        """发送已点未记结果：只读恢复，不重放输入或发送。"""

        try:
            fresh = self.r.actions.read_conversation(
                expected_ref=ref, timeout_s=_timeout(self.r.ctx)
            )
        except BossActionError:
            return _reply_unknown_result()
        if fresh.ref is None or fresh.ref.identity_ambiguous:
            return _reply_unknown_result()
        for expected, actual in (
            (ref.contact, fresh.ref.contact),
            (ref.company, fresh.ref.company),
        ):
            if expected is not None and expected != actual:
                return _reply_unknown_result()
        visible = [m for m in fresh.messages if m.direction.value != "system"]
        if not visible or visible[-1].direction.value != "outbound":
            return _reply_unknown_result()
        if (visible[-1].content or "").strip() != reply_text.strip():
            return _reply_unknown_result()
        # 目标入站必须仍在本次可见上下文中，且不能把旧同文出站当作新增证据。
        visible_keys = {
            key for key in (
                message_key_for(ref, conversation_key, message) for message in visible
            ) if key
        }
        if target_key not in visible_keys:
            return _reply_unknown_result()
        capture = records.load_hr_capture(owner.connection, state.get("capture_key") or "")
        if capture is None:
            return _reply_unknown_result()
        captured_same_text = sum(
            1 for row in capture.get("messages") or []
            if isinstance(row, dict)
            and row.get("direction") == "outbound"
            and isinstance(row.get("content"), str)
            and row["content"].strip() == reply_text.strip()
        )
        current_same_text = sum(
            1 for message in visible
            if message.direction.value == "outbound"
            and (message.content or "").strip() == reply_text.strip()
        )
        if current_same_text != captured_same_text + 1:
            return _reply_unknown_result()
        try:
            before_ref = records.graph_action_frame_reference(
                owner.connection, send_lease.decision_id
            )
        except records.RecordError:
            before_ref = None
        after = self._capture(state, "reply", "after", "回复发送结果核对")
        if not isinstance(before_ref, str) or after is None:
            return _reply_unknown_result()
        try:
            before = self.r.visual.load_frame(
                before_ref, role="before", caption="回复输入后",
                expected_package=self.r.actions.boss_package,
            )
        except (OSError, records.RecordError):
            return _reply_unknown_result()
        if self._visual_mode() != "always":
            # 兜底恢复分支失去 B2 的实时 performed 证据，即使 fallback 也保留视觉核对。
            self._bump_locked("visual_review_fallback")
        review = self._review(
            review_point="unread_reply", stage="send_check",
            frames=[before, after], target=ref, label=f"reply_send_observe:{target_key}",
        )
        if review.route != "proceed":
            return _reply_unknown_result()
        self.r.counts["reply_send_reconciled"] += 1
        return self._record_reply_sent(
            state, owner, target_key, conversation_key, reply_text, mode,
            reply_decision_id, send_lease, frame_ref=before_ref,
        )

