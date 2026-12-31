"""实现未读 HR 图的capture阶段节点。"""

from .helpers import *
from .nodes_base import _UnreadNodeBase

class _UnreadCaptureNodes(_UnreadNodeBase):
    def _take_chat_open_frame(self, conversation_key: str | None) -> Any:
        """取出打开会话审核刚采集的同一帧；会话键不符时保留原值返回 None。"""

        stashed = getattr(self.r, "chat_open_frame", None)
        if (
            isinstance(stashed, tuple) and len(stashed) == 2
            and stashed[0] == conversation_key
        ):
            self.r.chat_open_frame = None
            return stashed[1]
        return None

    def _discard_chat_open_frame(self, conversation_key: str | None) -> None:
        """丢弃本次会话尚未消费的打开会话帧，避免跨会话误用旧证据。"""

        stashed = getattr(self.r, "chat_open_frame", None)
        if (
            isinstance(stashed, tuple) and len(stashed) == 2
            and stashed[0] == conversation_key
        ):
            self.r.chat_open_frame = None

    def _review_open(
        self, state: UnreadGraphState, ref: ConversationRef,
        conversation_key: str | None, stage: str,
    ) -> dict[str, Any] | None:
        """打开会话后、采集前审核目标身份；不通过不读取历史也不写业务事实。

        采集到的同一帧按会话键暂存，供紧随其后的采集上下文复用，避免在同一
        未变化的聊天页上连续采集两帧；审核不通过时立即丢弃。
        """

        if not conversation_key:
            return {"stage": stage, **_pause(state, "conversation_identity_unavailable", "chat")}
        frame = self._capture(state, "chat_open", "current", "打开会话后")
        if frame is None:
            return {"stage": stage, **_pause(state, "visual_frame_unavailable", "chat")}
        self.r.chat_open_frame = (conversation_key, frame)
        # 结构确定：前台已核验、页面识别为聊天页（分类本身已要求聊天控件），身份已由
        # read_conversation(expected_ref) 核对；fallback 下跳过视觉，其余情况回退模型。
        chat_determinate = (
            frame.page.kind == PageKind.CHAT
            and bool(getattr(frame.input.foreground, "capture_verified", False))
        )
        if self._visual_skip(determinate=chat_determinate):
            return None
        opened = self._review(
            review_point="unread_chat_open", stage="open_check", frames=[frame],
            target=ref, label=f"chat_open:{conversation_key}",
        )
        if opened.status == "input_invalid":
            self._discard_chat_open_frame(conversation_key)
            return {"stage": stage, **_pause(state, "chat_open_visual_invalid", "chat")}
        if opened.route == "recover":
            self._discard_chat_open_frame(conversation_key)
            return self._request_recovery(state, stage, "chat", "visual_blocking_dialog")
        if opened.route != "proceed":
            self._discard_chat_open_frame(conversation_key)
            return {"stage": stage, **_pause(state, "chat_open_not_confirmed", "chat")}
        return None

    def _confirm_capture(
        self, state: UnreadGraphState, ref: ConversationRef,
        conversation_key: str | None, stage: str, capture: Any = None,
    ) -> dict[str, Any]:
        """采集完成后、写业务消息/完整快照前审核本次实际采集的页面上下文。

        fallback 下当 ``_analyze_snapshot`` 已返回 ``performed``（气泡方向明确）时，
        结构证据足以放行，跳过视觉；其余情况回退到模型确认页面上下文。
        """

        capture_result = capture.get("result") if isinstance(capture, dict) else None
        if self._visual_skip(determinate=capture_result == "performed"):
            self._discard_chat_open_frame(conversation_key)
            return {"stage": stage}
        frame = self._take_chat_open_frame(conversation_key) or self._capture(
            state, "capture", "current", "采集上下文",
        )
        if frame is None:
            return {"stage": stage, **_pause(state, "visual_frame_unavailable", "chat")}
        captured = self._review(
            review_point="unread_capture", stage="capture_check", frames=[frame],
            target=ref, label=f"capture:{conversation_key}",
        )
        if captured.status == "input_invalid":
            return {"stage": stage, **_pause(state, "capture_visual_invalid", "chat")}
        if captured.route == "recover":
            return self._request_recovery(state, stage, "chat", "visual_blocking_dialog")
        if captured.route != "proceed":
            return {"stage": stage, **_pause(state, "capture_visual_not_confirmed", "chat")}
        return {"stage": stage}

    def _confirm_capture_or_raise(
        self, state: UnreadGraphState, ref: ConversationRef,
        conversation_key: str | None, stage: str, capture: Any = None,
    ) -> None:
        """供采集回调使用：审核未通过时携带节点结果退出，阻止正式写入。"""

        result = self._confirm_capture(state, ref, conversation_key, stage, capture)
        if result.get("reason"):
            raise _CaptureReviewBlocked(result)

    def _abandon_pending(
        self,
        state: UnreadGraphState,
        owner_ctx: RunContext,
        decision_id: int,
        reason: str,
        *,
        counter: str = "resume_abandoned",
    ) -> dict[str, Any]:
        """放弃已无法定位的旧发现并转回新扫描，避免一次中断永久阻塞后续批次。

        仅用于恢复目标身份不可判定或目标已答复且无法完成采集的情况：把该发现记为
        已答复记 ``superseded``，身份不可判定记 ``not_performed``，不重放已发生动作；审计写入
        失败仍在原处暂停。
        """

        try:
            result = "superseded" if reason == "resume_stale_answered" else "not_performed"
            records.finish_unread_discovery(owner_ctx, decision_id, result)
        except records.RecordError:
            self._set_pause("resume_abandon_failed")
            return {"stage": "resume_pending", **_pause(state, "resume_abandon_failed")}
        self._bump(counter)
        self._update_checkpoint("resume_abandoned")
        return {
            "stage": "resume_abandoned",
            "entry_mode": "fresh",
            "pending_decision_id": None,
            "target": None,
            "capture_key": None,
            "conversation_key": None,
            "capture_result": None,
            "abandon_reason": reason,
        }

    def resume_pending(self, state: UnreadGraphState) -> dict[str, Any]:
        """续接旧 pending 观察：从当前聊天或按原身份打开后重新采集。"""

        decision_id = state.get("pending_decision_id")
        if not isinstance(decision_id, int):
            return {"stage": "resume_pending", **_pause(state, "pending_target_unavailable", "messages")}
        pending = next(
            (
                row for row in records.unresolved_unread_discoveries(self.r.ctx.connection)
                if row["decision_id"] == decision_id
            ),
            None,
        )
        if pending is None:
            return {"stage": "resume_pending", **_pause(state, "pending_target_unavailable", "messages")}
        pending_target = state.get("target_message_key")
        if (
            isinstance(pending_target, str)
            and state.get("capture_key")
            and state.get("conversation_key")
        ):
            pending_send = self._latest(
                REPLY_SEND_TYPE, pending_target, any_scope=True,
            )
            if pending_send is not None and (
                pending_send.inflight or pending_send.state in {"reserved", "unknown"}
            ):
                # 未决发送优先只读核对，不重新采集覆盖原发送前快照与帧引用。
                return {
                    "stage": "pending_send_reconcile",
                    "capture_result": "reply_reconcile",
                    "target_message_key": pending_target,
                    "entry_mode": "fresh",
                }
        owner = pending["operation_id"]
        pending_ref = _pending_target(pending)
        if pending_ref is not None:
            self.r.ui_recovery.begin_target(pending_ref)
        owner_ctx = replace(self.r.ctx, operation_id=owner)
        if pending_ref is not None and not pending_ref.identity_ambiguous and conversation_identity(pending_ref):
            try:
                # 保留列表自身配对截图供紧邻 scan_list 判断未读，不另行采集审核帧。
                listing = _read_message_list(
                    self.r.ctx, self.r.actions, self.r.recovery, self.r.ui_recovery,
                )
                matches = [row for row in listing.items
                           if not row.ref.identity_ambiguous
                           and conversation_identity(row.ref) == conversation_identity(pending_ref)]
                conversation_key = state.get("conversation_key") or records.boss_conversation_key(
                    pending_ref.company, pending_ref.contact, pending_ref.message_id,
                    job=pending_ref.job,
                )
                stale = (
                    len(matches) == 1
                    and records.conversation_last_message_answered(owner_ctx.connection, conversation_key)
                    and records.conversation_already_answered(
                        owner_ctx.connection, matches[0].ref, conversation_key=conversation_key)
                )
            except Exception:  # 预判失败不改变续接合同，仍完整打开、采集和核验。
                stale = False
            if stale:
                update = self._abandon_pending(
                    state, owner_ctx, decision_id, "resume_stale_answered",
                    counter="resume_stale_abandoned",
                )
                if update.get("stage") == "resume_abandoned":
                    self.r.stash_prefetched_listing(listing)
                return update
        try:
            opened = begin_resume_unread(
                owner_ctx, self.r.actions, decision_id, recovery=self.r.ui_recovery,
            )
        except BossActionError as error:
            if error.page is not None and error.page.kind == PageKind.DIALOG:
                return self._request_recovery(state, "resume_pending", "chat", error.reason)
            if error.reason in _RESUME_ABANDON_REASONS:
                return self._abandon_pending(state, owner_ctx, decision_id, error.reason)
            modal = self._request_known_modal_recovery(
                state, "resume_pending", "chat", error,
            )
            if modal is not None:
                return modal
            return self._request_device_recovery(
                state, "resume_pending", error.page.kind.value if error.page else "messages", error,
            )
        except _UnreadWorkflowPause as error:
            return {"stage": "resume_pending", **_pause(state, error.reason, error.page.value)}
        except records.RecordError as error:
            if error.reason in _RESUME_ABANDON_REASONS:
                return self._abandon_pending(state, owner_ctx, decision_id, error.reason)
            return {"stage": "resume_pending", **_pause(state, error.reason)}
        ref = opened["ref"]
        blocked = self._review_open(
            state, ref, opened.get("conversation_key"), "resume_pending",
        )
        if blocked is not None:
            return blocked
        try:
            capture = collect_capture(
                opened, self.r.actions,
                defer_completion=True, recovery=self.r.ui_recovery,
                confirm=lambda item: self._confirm_capture_or_raise(
                    state, ref, opened.get("conversation_key"), "resume_pending", item,
                ),
            )
        except _CaptureReviewBlocked as error:
            # 采集审核未通过时同样先查库：会话已答复就没有可推进的业务，
            # 按终态放弃该断点，避免每轮重复打开并在同一处暂停。
            conversation_key = opened.get("conversation_key")
            try:
                answered = (
                    isinstance(conversation_key, str)
                    and records.conversation_last_message_answered(
                        owner_ctx.connection, conversation_key)
                )
            except records.RecordError:
                answered = False
            if answered:
                return self._abandon_pending(
                    state, owner_ctx, decision_id, "resume_stale_answered",
                    counter="resume_stale_abandoned",
                )
            return error.result
        except BossActionError as error:
            if error.page is not None and error.page.kind == PageKind.DIALOG:
                return self._request_recovery(state, "resume_pending", "chat", error.reason)
            modal = self._request_known_modal_recovery(
                state, "resume_pending", "chat", error,
            )
            if modal is not None:
                return modal
            return {"stage": "resume_pending", **_pause(state, error.reason, error.page.kind.value if error.page else None)}
        except _UnreadWorkflowPause as error:
            return {"stage": "resume_pending", **_pause(state, error.reason, error.page.value)}
        except records.RecordError as error:
            return {"stage": "resume_pending", **_pause(state, error.reason)}
        finally:
            self._discard_chat_open_frame(opened.get("conversation_key"))
        capture_result = capture.get("result")
        target_key = capture.get("target_message_key") or state.get("target_message_key")
        if capture_result == "already_answered" and isinstance(target_key, str):
            pending_send = self._latest(
                REPLY_SEND_TYPE, target_key, any_scope=True,
            )
            if pending_send is not None and (
                pending_send.inflight or pending_send.state in {"reserved", "unknown"}
            ):
                # 重启看到我方新出站时，先核对未决发送，不把已点未记结果当成已完成。
                capture_result = "reply_reconcile"
        if capture_result == "needs_review":
            # 目标会话已答复且没有可确认的新入站：该断点无业务可推进，按终态放弃，
            # 避免每轮都重复打开采集；真正的新入站会在后续扫描中重新发现。
            conversation_key = capture.get("conversation_key")
            try:
                answered = (
                    isinstance(conversation_key, str)
                    and records.conversation_last_message_answered(
                        owner_ctx.connection, conversation_key)
                )
            except records.RecordError:
                answered = False
            if answered:
                return self._abandon_pending(
                    state, owner_ctx, decision_id, "resume_stale_answered",
                    counter="resume_stale_abandoned",
                )
        self.r.counts["opened"] += 1
        self.r.counts["resumed_pending"] += 1
        self.r.counts["evidence_saved"] += int(capture.get("evidence_saved_count", 0))
        update = {
            "stage": "pending_captured",
            "owner_operation_id": owner,
            "pending_decision_id": decision_id,
            "target": target_payload(ref),
            "observation_key": capture.get("observation_key"),
            "conversation_key": capture.get("conversation_key"),
            "capture_key": capture.get("capture_key"),
            "capture_result": capture_result,
            "inbound_keys": list(capture.get("inbound_keys") or []),
            "target_message_key": target_key,
            "conversation_attempts": int(state.get("conversation_attempts") or 0) + 1,
            "page_kind": PageKind.CHAT.value,
            "final_page": PageKind.CHAT.value,
            "candidate": None,
            "entry_mode": "fresh",
            # 续接的是本会话断点；上一会话的顶部动作完成标记不得沿用。
            "top_actions_settled": False,
        }
        self._update_checkpoint(
            "resume_captured",
            target=target_payload(ref),
            observation_key=capture.get("observation_key"),
            conversation_key=capture.get("conversation_key"),
            capture_key=capture.get("capture_key"),
            target_message_key=capture.get("target_message_key"),
            pending_decision_id=decision_id,
            last_confirmed_action="resume_captured",
        )
        return update

    @_timed("capture")
    def open_capture(self, state: UnreadGraphState) -> dict[str, Any]:
        """打开选中会话并保存采集上下文档；正式入库延后到串行持久化节点。"""

        # 扫描选中的列表视口只在本进程缓存一次：取用即释放，缺失/类型不符回退完整读取。
        listing = self.r.get_scratch(state.get("candidate_listing_handle"))
        self.r.drop_scratch(state.get("candidate_listing_handle"))
        if not isinstance(listing, ListPage):
            listing = None
        clear = {"candidate_listing_handle": None}
        payload = state.get("candidate")
        if not isinstance(payload, dict):
            return {"stage": "open_capture", **clear, **_pause(state, "candidate_identity_unavailable", "messages")}
        try:
            row = _summary_from_payload(payload)
        except records.RecordError as error:
            return {"stage": "open_capture", **clear, **_pause(state, error.reason, "messages")}
        self.r.ui_recovery.begin_target(row.ref)
        try:
            opened = begin_capture_unread(
                self.r.ctx, self.r.actions, row, recovery=self.r.ui_recovery,
                allow_read=bool(state.get("target_conversation")),
                include_history=not bool(state.get("target_conversation")),
                target_latest_inbound=bool(state.get("target_conversation")),
                listing=listing,
            )
        except BossActionError as error:
            if error.page is not None and error.page.kind == PageKind.DIALOG:
                return self._request_recovery(state, "open_capture", "chat", error.reason)
            if (state.get("target_conversation")
                    and error.reason in {"unsupported_page", "invalid_page"}):
                return {"stage": "open_capture", **_pause(
                    state, error.reason, error.page.kind.value if error.page else None,
                )}
            modal = self._request_known_modal_recovery(
                state, "open_capture", "chat", error,
            )
            if modal is not None:
                return modal
            return self._request_device_recovery(
                state, "open_capture", error.page.kind.value if error.page else "messages", error,
            )
        except _UnreadWorkflowPause as error:
            return {"stage": "open_capture", **_pause(state, error.reason, error.page.value)}
        except records.RecordError as error:
            return {"stage": "open_capture", **_pause(state, error.reason)}
        ref = row.ref
        blocked = self._review_open(
            state, ref, opened.get("conversation_key"), "open_capture",
        )
        if blocked is not None:
            return blocked
        open_frame = self._take_chat_open_frame(opened.get("conversation_key"))
        try:
            prepared = prepare_capture(opened)
        except BossActionError as error:
            if error.page is not None and error.page.kind == PageKind.DIALOG:
                return self._request_recovery(state, "open_capture", "chat", error.reason)
            modal = self._request_known_modal_recovery(
                state, "open_capture", "chat", error,
            )
            if modal is not None:
                return modal
            return self._request_device_recovery(
                state, "open_capture", error.page.kind.value if error.page else "messages", error,
            )
        except _UnreadWorkflowPause as error:
            return {"stage": "open_capture", **_pause(state, error.reason, error.page.value)}
        except records.RecordError as error:
            return {"stage": "open_capture", **_pause(state, error.reason)}
        capture = prepared["capture"]
        frame = open_frame or self._capture(state, "capture", "current", "采集上下文")
        if frame is None:
            return {"stage": "open_capture", **_pause(state, "visual_frame_unavailable", "chat")}
        # 新会话采集：释放上一会话残留的联合审核缓存，避免跨会话误用旧授权。
        self.r.drop_top_entries(capture.get("conversation_key"))
        # 并行分支在工作线程中不能访问业务库连接；把 HR 判断所需的既有
        # 回复状态与历史决定在串行节点预取，连同 capture 一起暂存本进程。
        prepared["decision_prefetch"] = self._decision_prefetch(self.r.ctx, capture)
        handle = self.r.put_scratch(prepared)
        update = {
            "stage": "target_captured",
            "owner_operation_id": self.r.ctx.operation_id,
            "pending_decision_id": capture.get("decision_id"),
            "target": target_payload(ref),
            "observation_key": capture.get("observation_key"),
            "conversation_key": capture.get("conversation_key"),
            "capture_key": capture.get("capture_key"),
            "capture_result": capture.get("result"),
            "capture_handle": handle,
            "candidate_listing_handle": None,
            "capture_frame_ref": frame.reference,
            "capture_review_result": None,
            "hr_decision_result": None,
            "top_entry_result": None,
            "top_entry_confirmed": False,
            # 新会话：上一会话的顶部动作完成标记不得沿用。
            "top_actions_settled": False,
            "inbound_keys": list(capture.get("inbound_keys") or []),
            "target_message_key": capture.get("target_message_key"),
            "conversation_attempts": int(state.get("conversation_attempts") or 0) + 1,
            "page_kind": PageKind.CHAT.value,
            "final_page": PageKind.CHAT.value,
            "candidate": None,
            "resume_state": None,
            "wechat_state": None,
            "phone_state": None,
            "reply_state": None,
            # 检查点按字段合并；本次已成功采集，旧失败的恢复请求不再有效。
            "recover_stage": None,
            "recover_expected_page": None,
            "recover_reason": None,
            "recover_target_stage": None,
            "recover_device_failure": None,
        }
        self._update_checkpoint(
            "target_captured",
            target=target_payload(ref),
            observation_key=capture.get("observation_key"),
            conversation_key=capture.get("conversation_key"),
            capture_key=capture.get("capture_key"),
            target_message_key=capture.get("target_message_key"),
            pending_decision_id=capture.get("decision_id"),
            last_confirmed_action="target_captured",
        )
        return update

    @_timed("context_review")
    def review_context_frame(self, state: UnreadGraphState) -> dict[str, Any]:
        """只读取已保存的采集帧做上下文审核，返回私有结果，不写业务记录。"""

        if state.get("terminal") or state.get("recover_stage"):
            return {}
        # 结构确定：_analyze_snapshot 返回 performed 表示气泡方向与证据键均明确；
        # fallback 下跳过视觉，needs_review/方向歧义时回退模型。跳过时不需要证据记录。
        if self._visual_skip(determinate=state.get("capture_result") == "performed"):
            return {"capture_review_result": {
                "status": "ok", "route": "proceed", "reason": None, "skipped": True,
            }}
        ref = _ref_from_state(state)
        frame_ref = state.get("capture_frame_ref")
        if ref is None or not isinstance(frame_ref, str):
            return {"capture_review_result": {
                "status": "error", "route": "pause",
                "reason": "visual_frame_unavailable",
            }}
        try:
            frame = self.r.visual.load_frame(
                frame_ref, role="current", caption="采集上下文",
                expected_package=self.r.actions.boss_package,
            )
        except (OSError, ValueError, KeyError):
            return {"capture_review_result": {
                "status": "error", "route": "pause",
                "reason": "visual_frame_unavailable", "evidence_ref": frame_ref,
            }}
        label = f"capture:{state.get('conversation_key')}"
        try:
            capture_ref, result = self._review_readonly(
                review_point="unread_capture", stage="capture_check", frames=[frame],
                target=ref, label=label,
            )
        except Exception:
            # 工作线程分支内的异常必须收敛为私有暂停结果，不抛到图外；此时没有
            # 模型结论，只保留稳定原因与已知证据引用，不写原文或图像。
            return {"capture_review_result": {
                "status": "error", "route": "pause",
                "reason": "capture_visual_unavailable", "evidence_ref": frame_ref,
            }}
        if result.status == "input_invalid":
            return {"capture_review_result": self._capture_failure(
                "invalid", "pause", "capture_visual_invalid", frame_ref,
                capture_ref, result, label,
            )}
        if result.route == "recover":
            return {"capture_review_result": self._capture_failure(
                "pause", "recover", "visual_blocking_dialog", frame_ref,
                capture_ref, result, label,
            )}
        if result.route != "proceed":
            return {"capture_review_result": self._capture_failure(
                "pause", "pause", "capture_visual_not_confirmed", frame_ref,
                capture_ref, result, label,
            )}
        try:
            payload = self._review_payload(
                review_point="unread_capture", stage="capture_check", label=label,
                result=result,
            )
        except Exception:
            return {"capture_review_result": {
                "status": "error", "route": "pause",
                "reason": "capture_visual_unavailable", "evidence_ref": frame_ref,
            }}
        self.r.put_review(frame_ref, (capture_ref, payload))
        return {
            "capture_review_result": {
                "status": "ok", "route": "proceed", "reason": None,
                "evidence_ref": frame_ref,
            },
        }

    def _capture_failure(
        self, status: str, route: str, reason: str, frame_ref: str,
        capture_ref: str, result: Any, label: str,
    ) -> dict[str, Any]:
        """构造采集审核失败的脱敏结果，并暂存待串行节点落库的审核 payload。

        审核失败同样要留下可关联的视觉结论与帧引用，但本节点可能在只读工作线程中
        运行，不能写库；这里只把脱敏 payload 放进本进程存储，由汇合后的串行审计
        节点恰写入一次。模型异常没有结论时由调用方走另一分支，不经过此处。
        """

        try:
            payload = self._review_payload(
                review_point="unread_capture", stage="capture_check", label=label,
                result=result,
            )
            self.r.put_review(frame_ref, (capture_ref, payload))
        except Exception:
            return {
                "status": "error", "route": "pause",
                "reason": "capture_visual_unavailable", "evidence_ref": frame_ref,
            }
        return {
            "status": status, "route": route, "reason": reason,
            "evidence_ref": frame_ref, "audit_required": True,
        }

    @_timed("hr_intent")
    def infer_hr_intent(self, state: UnreadGraphState) -> dict[str, Any]:
        """并行只读分支：用本进程预取的采集与既有事实计算 HR 意图。

        本节点可能在工作线程中运行，因此不访问业务库连接、不写库、不更新
        计数或证据序号。句柄缺失（进程重启、旧检查点）时返回 ``recompute``
        私有结果，由汇合节点转到串行重算节点，而不是在工作线程里回读数据库。
        """

        if state.get("terminal") or state.get("recover_stage"):
            return {}
        ref = _ref_from_state(state)
        if ref is None:
            return {"hr_decision_result": {
                "status": "error", "route": "pause",
                "reason": "conversation_identity_unavailable",
            }}
        prepared = self.r.get_scratch(state.get("capture_handle"))
        if not isinstance(prepared, dict) or not isinstance(prepared.get("capture"), dict):
            return {"hr_decision_result": {
                "status": "recompute", "route": "none",
                "reason": "capture_handle_unavailable",
            }}
        owner = self.r.owner_ctx(state)
        prefetch = prepared.get("decision_prefetch")
        return {"hr_decision_result": self._decision_result(
            owner, prepared["capture"], ref,
            prefetch=prefetch if isinstance(prefetch, dict) else None,
            explicit_target=bool(state.get("target_conversation")),
        )}

    @_timed("hr_intent")
    def infer_hr_intent_serial(self, state: UnreadGraphState) -> dict[str, Any]:
        """串行重算 HR 意图：仅在句柄缺失时按已存快照补算，不重放设备动作。

        该节点在主线程运行，可按 ``capture_key`` 回读数据库；已完成回复仍按
        既有记录跳过，不因并行优化自动重试或重放 unknown。
        """

        if state.get("terminal") or state.get("recover_stage"):
            return {}
        owner = self.r.owner_ctx(state)
        ref = _ref_from_state(state)
        if ref is None:
            return {"hr_decision_result": {
                "status": "error", "route": "pause",
                "reason": "conversation_identity_unavailable",
            }}
        capture_key = state.get("capture_key")
        capture = (
            records.load_hr_capture(owner.connection, capture_key)
            if isinstance(capture_key, str) else None
        )
        if not isinstance(capture, dict):
            return {"hr_decision_result": {
                "status": "error", "route": "pause",
                "reason": "captured_context_unavailable",
            }}
        prefetch = self._decision_prefetch(owner, capture)
        return {"hr_decision_result": self._decision_result(
            owner, capture, ref, prefetch=prefetch,
            explicit_target=bool(state.get("target_conversation")),
        )}

    def merge_conversation_results(self, state: UnreadGraphState) -> dict[str, Any]:
        """校验并行只读分支结果；任一失败只暂停，不进入写入节点。

        汇合前计算真实的汇合等待：本节点开始时刻减去上下文审核、HR 意图与顶部入口
        联合审核中最晚的结束时刻。计时只写阶段名、耗时与等待毫秒，不含正文。
        """

        started = time.monotonic()
        branch_end = self.r.latest_phase_end(("context_review", "hr_intent", "top_entries"))
        wait_s = max(0.0, started - branch_end) if branch_end is not None else None
        result = self._merge_conversation_results(state)
        status = "pause" if result.get("terminal") == "paused" else (
            "recover" if result.get("recover_stage") else "ok")
        wait_ms = None if wait_s is None else wait_s * 1000.0
        self.r.record_phase("merge", started, status, wait_ms=wait_ms)
        return result

    def audit_capture_failure(self, state: UnreadGraphState) -> dict[str, Any]:
        """串行落库采集审核失败审计，随后按原原因暂停；每次失败恰写一次。"""

        review = state.get("capture_review_result") or {}
        record = self.r.pop_review(review.get("evidence_ref"))
        if record is not None and not self._save_review(record[0], record[1]):
            return {"stage": "audit_capture_failure", **_pause(
                state, "visual_review_record_failed", "chat")}
        reason = review.get("reason") or "capture_visual_not_confirmed"
        if review.get("status") == "ok":
            decision = state.get("hr_decision_result") or {}
            reason = decision.get("reason") or "hr_decision_unavailable"
        if review.get("route") == "recover":
            return self._request_recovery(
                state, "open_capture", "chat", "visual_blocking_dialog")
        if (
            state.get("capture_result") == "performed"
            and _ref_from_state(state) is not None
            and isinstance(state.get("capture_key"), str)
            and review.get("status") != "ok"
            and reason not in {
                "visual_frame_unavailable", "conversation_identity_unavailable",
                "chat_open_not_confirmed", "capture_visual_invalid",
                "captured_context_unavailable",
            }
        ):
            return {"stage": "audit_capture_failure", "preserve_pending": True,
                    "skip_conversation": True, "pending_finish_result": "needs_review",
                    "reason": reason}
        return {"stage": "audit_capture_failure", **_pause(state, reason, "chat")}

    def _merge_conversation_results(self, state: UnreadGraphState) -> dict[str, Any]:
        """汇合节点主体：仅校验结果并决定路由，不做任何设备或数据库写入。"""

        if state.get("terminal") or state.get("recover_stage"):
            return {}
        review = state.get("capture_review_result")
        if not isinstance(review, dict):
            return {"stage": "merge_conversation_results", **_pause(
                state, "capture_visual_not_confirmed", "chat")}
        if review.get("audit_required"):
            # 审核失败也要留痕：转到串行节点恰写一次脱敏审核记录后暂停。
            return {"stage": "merge_audit_capture"}
        if review.get("route") == "recover":
            return self._request_recovery(
                state, "open_capture", "chat", "visual_blocking_dialog")
        if review.get("status") != "ok":
            reason = review.get("reason") or "capture_visual_not_confirmed"
            return {"stage": "merge_conversation_results", **_pause(state, reason, "chat")}
        if state.get("capture_result") != "performed":
            # 采集结果本身不可判断：不启动模型，持久化后按 needs_review 结案并回列表继续扫描。
            return {"stage": "results_merged"}
        decision = state.get("hr_decision_result")
        if not isinstance(decision, dict):
            return {"stage": "merge_audit_capture"}
        if decision.get("status") == "recompute":
            # 分支在工作线程中无法回读数据库：转到串行节点按已存快照补算。
            return {"stage": "merge_recompute"}
        if decision.get("status") != "ok":
            return {"stage": "merge_audit_capture"}
        return {"stage": "results_merged"}

    @_timed("persist")
    def persist_conversation_results(self, state: UnreadGraphState) -> dict[str, Any]:
        """串行写审核记录、正式快照与决定；任一步失败即暂停且不再写后续事实。"""

        if state.get("terminal") or state.get("recover_stage"):
            return {}
        owner = self.r.owner_ctx(state)
        handle = state.get("capture_handle")
        prepared = self.r.get_scratch(handle)
        if not isinstance(prepared, dict) or not isinstance(prepared.get("capture"), dict):
            return {"stage": "persist_conversation_results", **_pause(
                state, "captured_context_unavailable", "chat")}
        capture = prepared["capture"]
        performed = state.get("capture_result") == "performed"
        review = state.get("capture_review_result") or {}
        if not review.get("skipped"):
            # 只有真实发生视觉审核时才要求写审核记录；fallback 跳过时无记录可写。
            record = self.r.pop_review(review.get("evidence_ref"))
            if record is None or not self._save_review(record[0], record[1]):
                return {"stage": "persist_conversation_results", **_pause(
                    state, "visual_review_record_failed", "chat")}
        decision = state.get("hr_decision_result") or {}
        try:
            commit_capture(
                owner, capture.get("decision_id"), capture, prepared.get("entries") or [],
                finalize=False,
            )
        except records.RecordError as error:
            return {"stage": "persist_conversation_results", **_pause(
                state, error.reason, "chat")}
        self.r.counts["discovered"] += 1
        self.r.counts["opened"] += 1
        self.r.counts["evidence_saved"] += int(capture.get("evidence_saved_count", 0))
        # 保留 capture_frame_ref 供其后顶部联合审核复用同一聊天帧；含正文的
        # scratch 句柄与只读分支结果在此清除，避免正文进入后续节点或检查点。
        cleared = {
            "capture_handle": None,
            "capture_review_result": None,
            "hr_decision_result": None,
        }
        if performed and decision.get("status") == "ok":
            decided = self._persist_decision(state, owner, capture)
            self.r.drop_scratch(handle)
            return {**cleared, **decided}
        if capture.get("result") == "already_answered" and isinstance(capture.get("decision_id"), int):
            # 已答会话在扫描路径同样结案并对账待办，避免每轮重新打开同一会话。
            try:
                self._reconcile_already_answered(
                    owner, capture.get("target_message_key")
                    or (capture.get("inbound_keys") or [None])[-1])
                records.finish_unread_discovery(
                    owner, capture["decision_id"], "already_answered", capture=capture)
            except records.RecordError as error:
                return {"stage": "persist_conversation_results", **_pause(
                    state, error.reason, "chat")}
        self.r.drop_scratch(handle)
        if not performed:
            # 采集结果不可判断（如无 HR 文本入站）：保留观察与部分快照，把发现记为
            # needs_review 后回列表继续扫描后续未读，不再让整批在首个此类会话收尾。
            return {**cleared, "stage": "target_captured",
                    "pending_finish_result": "needs_review"}
        return {**cleared, "stage": "target_captured"}

