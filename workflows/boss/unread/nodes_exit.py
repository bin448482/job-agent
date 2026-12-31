"""实现未读 HR 图的exit阶段节点。"""

import sqlite3

from .helpers import *
from .nodes_base import _UnreadNodeBase
from database.queries import transaction
from ...unread_review import save_unread_review

class _UnreadExitNodes(_UnreadNodeBase):
    def _take_return_to_before(
        self, conversation_key: str | None,
    ) -> tuple[PageState, str] | None:
        """取出并清除回复成功后暂存的返回前证据；会话不符或证据不全返回 None。"""

        stashed = getattr(self.r, "return_to_before", None)
        if not (isinstance(stashed, tuple) and len(stashed) == 3):
            return None
        self.r.return_to_before = None
        key, page, xml = stashed
        if (
            key != conversation_key
            or not isinstance(page, PageState)
            or page.kind != PageKind.CHAT
            or not isinstance(xml, str)
            or not xml.strip()
        ):
            return None
        return page, xml

    def _return_to_snapshot(
        self, target: str, *, before: tuple[PageState, str] | None = None,
    ) -> tuple[Any, str | None]:
        """优先调用带快照的返回动作；旧替身或测试替身回退原 return_to。"""

        snapshot_method = getattr(type(self.r.actions), "return_to_snapshot", None)
        if callable(snapshot_method):
            kwargs: dict[str, Any] = {"timeout_s": _timeout(self.r.ctx)}
            if before is not None:
                kwargs["before"] = before
            return self.r.actions.return_to_snapshot(target, **kwargs)
        return self.r.actions.return_to(target, timeout_s=_timeout(self.r.ctx)), None

    def finish_conversation(self, state: UnreadGraphState) -> dict[str, Any]:
        """按本次会话结果收尾 discovery；未授权回复保留 pending 供后续授权。"""

        if state.get("preserve_pending"):
            owner = self.r.owner_ctx(state)
            if owner.connection is not None:
                kind = (
                    "top_entry_unconfirmed"
                    if state.get("top_entry_unconfirmed")
                    else "capture_review_pending"
                )
                try:
                    save_unread_review(
                        owner,
                        kind=kind,
                        category="B",
                        reason=str(state.get("reason") or "conversation_review_required"),
                        conversation_key=state.get("conversation_key"),
                    )
                except records.RecordError as error:
                    return {"stage": "finish_conversation", **_pause(
                        state, error.reason, "chat")}
            self.r.drop_top_entries(state.get("conversation_key"))
            self._update_checkpoint(
                "conversation_review_pending",
                pause_reason=state.get("reason") or "conversation_review_required",
            )
            ref = _ref_from_state(state)
            handled = list(state.get("handled") or [])
            handled_key = _identity_key(ref)
            if handled_key and handled_key not in handled:
                handled.append(handled_key)
            return {"stage": "conversation_review_pending", "handled": handled,
                    "preserve_pending": False, "final_page": "chat"}
        if state.get("skip_conversation"):
            # 动作结果未知：只记录并继续扫描，不重放、不停批。
            self._bump("action_unknown_continued")
        if state.get("action_confirmation_pending") and not _attachment_confirmation_authorized(state):
            owner = self.r.owner_ctx(state)
            target_key = state.get("target_message_key")
            if isinstance(target_key, str):
                try:
                    evidence = records.hr_evidence(owner.connection, target_key)
                    previous = records.previous_hr_decision(owner.connection, target_key)
                    parameters = (previous or {}).get("payload", {}).get("parameters", {})
                    _, created = records.save_hr_followup(
                        owner, target_key,
                        _task_record(target_key, evidence["content"], parameters, None),
                    )
                    self.r.counts["human_tasks_created"] += int(created)
                except records.RecordError as error:
                    return {"stage": "finish_conversation", **_pause(state, error.reason, "chat")}
        result = state.get("pending_finish_result") or "not_performed"
        leave_open = bool(state.get("finish_leave_open"))
        return self._complete_conversation(state, result, leave_open)

    def _complete_conversation(
        self, state: UnreadGraphState, result: str, leave_open: bool,
    ) -> dict[str, Any]:
        """按给定结果收尾 discovery：成功追加 handled，失败暂停且不改写结果。"""

        self.r.drop_top_entries(state.get("conversation_key"))
        owner = self.r.owner_ctx(state)
        decision_id = state.get("pending_decision_id")
        capture_key = state.get("capture_key")
        ref = _ref_from_state(state)
        handled_key = _identity_key(ref)
        handled = list(state.get("handled") or [])
        if handled_key and handled_key not in handled:
            handled.append(handled_key)
        if leave_open:
            self._update_checkpoint(
                "conversation_left_open",
                pause_reason="reply_authorization_missing",
                side_effect_state="not_performed",
            )
            return {
                "stage": "conversation_finished",
                "handled": handled,
                "finish_leave_open": False,
                "fingerprint_reset": True,
            }
        capture = None
        if isinstance(capture_key, str):
            capture = records.load_hr_capture(owner.connection, capture_key)
        if not isinstance(decision_id, int) or capture is None:
            return {"stage": "finish_conversation", **_pause(state, "capture_record_unavailable", "chat")}
        try:
            if result == "performed":
                records.finish_unread_discovery(
                    owner, decision_id, "performed",
                    evidence_message_key=state.get("target_message_key"), capture=capture,
                )
            else:
                records.finish_unread_discovery(owner, decision_id, result, capture=capture)
            if result == "needs_review" and owner.connection is not None:
                save_unread_review(
                    owner,
                    kind="capture_needs_review",
                    category="B",
                    reason=str(capture.get("reason") or "capture_needs_review"),
                    conversation_key=(
                        state.get("conversation_key") or capture.get("conversation_key")
                    ),
                )
        except records.RecordError as error:
            return {"stage": "finish_conversation", **_pause(state, error.reason, "chat")}
        self._update_checkpoint(
            "conversation_finished",
            last_confirmed_action="conversation_finished",
            side_effect_state="not_performed" if result != "performed" else None,
        )
        return {
            "stage": "conversation_finished",
            "handled": handled,
            "finish_leave_open": False,
        }

    def _record_rejected_delete(
        self,
        owner: RunContext,
        conversation_key: str,
        result: str,
        *,
        authorized: bool,
        attempt: int = 1,
        device_operation_id: str | None = None,
        evidence_ref: str | None = None,
        reason: str | None = None,
    ) -> int | None:
        """写一条 rejected_delete 审计；失败时设置暂停并返回 False，停止后续删除。"""

        try:
            return records.save_rejected_delete(
                owner,
                conversation_key=conversation_key,
                result=result,
                authorized=authorized,
                attempt=attempt,
                device_operation_id=device_operation_id,
                evidence_ref=evidence_ref,
                reason=reason,
            )
        except records.RecordError:
            self._set_pause("rejected_delete_audit_failed")
            return None

    def _finish_rejected_delete_reservation(
        self, owner: RunContext, decision_id: int, result: str, *, attempt: int,
        device_operation_id: str | None = None, evidence_ref: str | None = None,
        reason: str | None = None,
    ) -> bool:
        """核销动作前的 rejected_delete 预留，避免终态前留下可误读记录。"""

        payload: dict[str, Any] = {
            "version": 1, "state": result, "attempt": attempt, "authorized": True,
        }
        if device_operation_id is not None:
            payload["device_operation_id"] = device_operation_id
        if evidence_ref is not None:
            payload["evidence_ref"] = evidence_ref
        if reason is not None:
            payload["reason"] = reason
        try:
            with transaction(owner.connection):
                cursor = owner.connection.execute(
                    """UPDATE workflow_decisions
                       SET decision_value = ?, action_taken = ?, action_result = ?, updated_at = ?
                       WHERE id = ? AND operation_id = ? AND decision_type = ?
                         AND action_result = 'unknown'""",
                    (json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                     int(result == "performed"), result, owner.now_local(), decision_id,
                     owner.operation_id, records.REJECTED_DELETE_DECISION),
                )
                if cursor.rowcount != 1:
                    raise records.RecordError("rejected_delete_reservation_unavailable")
        except (records.RecordError, sqlite3.Error):
            self._set_pause("rejected_delete_audit_failed")
            return False
        return True

    def _save_rejected_delete_evidence(self, stage: str) -> str | None:
        """尽力把当前截图/XML/前台证据写入忽略目录并返回相对引用；失败返回 None。"""

        try:
            evidence = self.r.actions.capture_recovery_evidence(
                timeout_s=_timeout(self.r.ctx)
            )
        except Exception:
            return None
        self.r.ui_recovery.evidence_count += 1
        try:
            return save_evidence(
                self.r.ui_recovery.evidence_root,
                evidence,
                operation_id=self.r.ctx.operation_id,
                sequence=self.r.ui_recovery.evidence_count,
                stage=stage,
            )
        except records.RecordError:
            return None

    def _call_rejected_delete(
        self, ref: ConversationRef, listing: Any,
    ) -> dict[str, Any]:
        """调用一次 B4 删除并收敛为 performed/not_performed/unknown 三态。"""

        try:
            result = self.r.actions.delete_conversation(
                ref, timeout_s=_timeout(self.r.ctx), before=listing,
            )
        except BossActionError as error:
            return {
                "status": "unknown" if error.effect_may_have_occurred else "not_performed",
                "reason": error.reason,
                "effect": bool(error.effect_may_have_occurred),
                "device_operation_id": error.device_operation_id,
            }
        except Exception:
            return {
                "status": "unknown", "reason": "delete_unavailable",
                "effect": True, "device_operation_id": None,
            }
        status = getattr(result, "status", None)
        if status == "deleted":
            normalized = "performed"
        elif status == "not_performed":
            normalized = "not_performed"
        else:
            normalized = "unknown"
        return {
            "status": normalized,
            "reason": getattr(result, "reason", None),
            "effect": bool(getattr(result, "effect_may_have_occurred", False)),
            "device_operation_id": None,
        }

    def _unique_target_row(self, listing: Any, target_key: str | None) -> Any:
        """在当前视口按会话身份唯一定位目标行；缺失或歧义返回 None。"""

        if target_key is None or listing is None:
            return None
        matches = [
            row for row in getattr(listing, "items", ())
            if _identity_key(getattr(row, "ref", None)) == target_key
        ]
        if len(matches) != 1:
            return None
        row = matches[0]
        if getattr(row.ref, "identity_ambiguous", False):
            return None
        return row

    def _rejected_delete_continue_after_finish(
        self, state: UnreadGraphState, *, stage: str, listing: ListPage | None = None,
    ) -> dict[str, Any]:
        """结束 discovery；仅无删除路径传入列表，暂存供收尾恢复筛选。"""

        finish = self._complete_conversation(state, "performed", False)
        if finish.get("terminal") == "paused":
            return finish
        self.r.drop_scratch(state.get("restore_filter_listing_handle"))
        return {
            **finish,
            "stage": stage,
            "rejected_delete_continue": True,
            "page_kind": PageKind.MESSAGES.value,
            "final_page": PageKind.MESSAGES.value,
            "restore_filter_listing_handle": (
                self.r.put_scratch(listing) if isinstance(listing, ListPage) else None
            ),
        }

    def _continue_after_unknown_delete(
        self, state: UnreadGraphState, reason: str,
    ) -> dict[str, Any]:
        """删除结果未知后只读核验消息列表和筛选状态，再继续扫描。"""

        try:
            page, returned_xml = self._return_to_snapshot("messages")
            if page.kind != PageKind.MESSAGES:
                return {"stage": "rejected_delete", **_pause(
                    state, "rejected_delete_unknown_page_unconfirmed", page.kind.value)}
            listing = _read_message_list(
                self.r.ctx, self.r.actions, self.r.recovery, self.r.ui_recovery,
                include_screenshot=False,
                before=(page, returned_xml) if isinstance(returned_xml, str) else None,
            )
        except Exception as error:
            failure = getattr(error, "reason", "rejected_delete_unknown_list_unavailable")
            return {"stage": "rejected_delete", **_pause(state, failure, "messages")}
        if getattr(listing, "filter_active", None) is None:
            return {"stage": "rejected_delete", **_pause(
                state, "rejected_delete_unknown_filter_unconfirmed", "messages")}
        return {
            "stage": "rejected_delete_unknown", "rejected_delete_continue": True,
            "preserve_pending": True, "skip_conversation": True,
            "pending_finish_result": "needs_review", "reason": reason,
            "page_kind": PageKind.MESSAGES.value, "final_page": PageKind.MESSAGES.value,
        }

    def _rejected_delete_skipped(
        self, state: UnreadGraphState, owner: RunContext, conversation_key: str,
        reason: str, listing: ListPage | None = None,
    ) -> dict[str, Any]:
        """无法唯一定位时审计并跳过；已有列表可供筛选恢复，不改变扫描。"""

        if not self._record_rejected_delete(
            owner, conversation_key, "skipped_identity_unresolved",
            authorized=True, reason=reason,
        ):
            return {"stage": "rejected_delete", **_pause(
                state, "rejected_delete_audit_failed", "chat")}
        if owner.connection is not None:
            try:
                save_unread_review(
                    owner,
                    kind="rejected_delete_skipped",
                    category="B",
                    reason=str(reason or "identity_unresolved"),
                    conversation_key=conversation_key,
                )
            except records.RecordError:
                return {"stage": "rejected_delete", **_pause(
                    state, "rejected_delete_audit_failed", "chat")}
        self._bump("rejected_delete_skipped")
        return self._rejected_delete_continue_after_finish(
            state, stage="rejected_delete_skipped", listing=listing)

    def rejected_delete(self, state: UnreadGraphState) -> dict[str, Any]:
        """拒绝后的收尾：未授权沿用原拒绝路径；授权则最多一次有界删除手机端会话。"""

        owner = self.r.owner_ctx(state)
        ref = _ref_from_state(state)
        conversation_key = state.get("conversation_key")
        if ref is None or not isinstance(conversation_key, str) or not conversation_key:
            return {"stage": "rejected_delete", **_pause(
                state, "conversation_identity_unavailable", "chat")}
        connection = self.r.ctx.connection
        pending_unknown_delete = None
        if connection is not None:
            for row in connection.execute(
                """SELECT decision_value FROM workflow_decisions WHERE workflow_id = ?
                   AND decision_type = 'rejected_delete' AND subject_key = ?
                   ORDER BY id DESC LIMIT 1""",
                (UNREAD_GRAPH_WORKFLOW_ID, conversation_key),
            ):
                try:
                    payload = json.loads(row["decision_value"])
                except (TypeError, ValueError):
                    payload = None
                if isinstance(payload, dict) and payload.get("reason") == "delete_inflight":
                    return {"stage": "rejected_delete_inflight_pending", **_pause(
                        state, "rejected_delete_inflight_review_required", "messages")}
            for row in connection.execute(
                """SELECT decision_value FROM workflow_decisions WHERE workflow_id = ?
                   AND decision_type = 'hr_followup' AND action_result = 'pending'""",
                (UNREAD_GRAPH_WORKFLOW_ID,),
            ):
                try:
                    payload = json.loads(row["decision_value"])
                except (TypeError, ValueError):
                    continue
                if (isinstance(payload, dict)
                        and payload.get("unknown_action_type") == "rejected_delete"
                        and payload.get("conversation_key") == conversation_key):
                    pending_unknown_delete = True
                    break
        if pending_unknown_delete is not None:
            self._bump("rejected_delete_skipped")
            return self._rejected_delete_continue_after_finish(
                state, stage="rejected_delete_unknown_pending_skipped",
            )
        if not self.r.authorize_delete_rejected:
            if not self._record_rejected_delete(
                owner, conversation_key, "not_authorized", authorized=False,
            ):
                return {"stage": "rejected_delete", **_pause(
                    state, "rejected_delete_audit_failed", "chat")}
            self._bump("rejected_delete_not_authorized")
            # 未授权：沿用现有拒绝路径（不点顶部动作；是否回复仍由回复节点与授权决定）。
            return {
                "stage": "rejected_delete_not_authorized",
                "rejected_delete_continue": False,
                "rejected_delete_result": "not_authorized",
            }
        target_key = _identity_key(ref)
        if target_key is None or ref.identity_ambiguous:
            return self._rejected_delete_skipped(
                state, owner, conversation_key, "identity_unresolved")
        try:
            page, returned_xml = self._return_to_snapshot("messages")
            if page.kind != PageKind.MESSAGES:
                return self._rejected_delete_skipped(
                    state, owner, conversation_key, "page_not_messages")
            listing = _read_message_list(
                self.r.ctx, self.r.actions, self.r.recovery, self.r.ui_recovery,
                include_screenshot=False,
                before=(page, returned_xml) if isinstance(returned_xml, str) else None,
            )
        except _UnreadWorkflowPause as error:
            return {"stage": "rejected_delete", **_pause(
                state, error.reason, error.page.value)}
        except BossActionError as error:
            if error.page is not None and error.page.kind == PageKind.DIALOG:
                return self._request_recovery(
                    state, "rejected_delete", "messages", error.reason)
            return self._rejected_delete_skipped(
                state, owner, conversation_key, "page_not_messages")
        except records.RecordError as error:
            return {"stage": "rejected_delete", **_pause(state, error.reason)}
        except Exception:
            return self._rejected_delete_skipped(
                state, owner, conversation_key, "page_not_messages")
        if getattr(listing, "filter_active", None) is None:
            return self._rejected_delete_skipped(
                state, owner, conversation_key, "filter_state_unknown", listing=listing)
        if self._unique_target_row(listing, target_key) is None:
            return self._rejected_delete_skipped(
                state, owner, conversation_key, "identity_unresolved", listing=listing)
        return self._run_rejected_delete_attempts(
            state, owner, ref, conversation_key, listing, target_key)

    def _run_rejected_delete_attempts(
        self, state: UnreadGraphState, owner: RunContext, ref: ConversationRef,
        conversation_key: str, listing: Any, target_key: str | None,
    ) -> dict[str, Any]:
        """有界删除：成功继续；unknown 立即停止；无副作用失败最多恢复并重试一次。"""

        first_reservation = self._record_rejected_delete(
            owner, conversation_key, "unknown", authorized=True,
            attempt=1, reason="delete_inflight",
        )
        if first_reservation is None:
            return {"stage": "rejected_delete", **_pause(
                state, "rejected_delete_audit_failed", "chat")}
        first = self._call_rejected_delete(ref, listing)
        if first["status"] == "performed":
            if not self._finish_rejected_delete_reservation(
                owner, first_reservation, "performed",
                attempt=1, device_operation_id=first.get("device_operation_id"),
            ):
                return {"stage": "rejected_delete", **_pause(
                    state, "rejected_delete_audit_failed", "chat")}
            self._bump("rejected_deleted")
            return self._rejected_delete_continue_after_finish(
                state, stage="rejected_deleted")
        if first["status"] == "unknown":
            evidence_ref = self._save_rejected_delete_evidence(
                "rejected_delete_unknown")
            if not self._finish_rejected_delete_reservation(
                owner, first_reservation, "unknown",
                attempt=1, device_operation_id=first.get("device_operation_id"),
                evidence_ref=evidence_ref, reason=first.get("reason"),
            ):
                return {"stage": "rejected_delete", **_pause(
                    state, "rejected_delete_audit_failed", "chat")}
            self._bump("rejected_delete_unknown")
            message_key = state.get("target_message_key")
            if isinstance(message_key, str):
                self._ensure_unknown_followup(
                    conversation_key, message_key, "rejected_delete", "unknown_delete",
                    evidence_ref,
                )
            return self._continue_after_unknown_delete(state, "rejected_delete_unknown")
        # not_performed 且确定无副作用：先记一次审计，再做一次有界恢复。
        evidence_ref = self._save_rejected_delete_evidence(
            "rejected_delete_not_performed")
        if not self._finish_rejected_delete_reservation(
            owner, first_reservation, "not_performed",
            attempt=1, device_operation_id=first.get("device_operation_id"),
            evidence_ref=evidence_ref, reason=first.get("reason"),
        ):
            return {"stage": "rejected_delete", **_pause(
                state, "rejected_delete_audit_failed", "chat")}
        outcome = self.r.ui_recovery.recover(
            expected_page=PageKind.MESSAGES,
            accepted_pages=(PageKind.MESSAGES,),
            target=ref,
            stage="rejected_delete_recovery",
            reason=first.get("reason") or "delete_not_performed",
        )
        if (
            not outcome.recovered
            or outcome.page is None
            or outcome.page.kind != PageKind.MESSAGES
        ):
            self._bump("rejected_delete_not_performed")
            return {"stage": "rejected_delete", **_pause(
                state, outcome.reason or "rejected_delete_not_performed", "messages")}
        try:
            retry_listing = _read_message_list(
                self.r.ctx, self.r.actions, self.r.recovery, self.r.ui_recovery,
                include_screenshot=False,
            )
        except Exception:
            retry_listing = None
        if self._unique_target_row(retry_listing, target_key) is None:
            if not self._record_rejected_delete(
                owner, conversation_key, "not_performed", authorized=True,
                attempt=2, evidence_ref=evidence_ref, reason="target_unavailable",
            ):
                return {"stage": "rejected_delete", **_pause(
                    state, "rejected_delete_audit_failed", "chat")}
            self._bump("rejected_delete_not_performed")
            return {"stage": "rejected_delete", **_pause(
                state, "rejected_delete_not_performed", "messages")}
        second_reservation = self._record_rejected_delete(
            owner, conversation_key, "unknown", authorized=True,
            attempt=2, reason="delete_inflight",
        )
        if second_reservation is None:
            return {"stage": "rejected_delete", **_pause(
                state, "rejected_delete_audit_failed", "chat")}
        second = self._call_rejected_delete(ref, retry_listing)
        if second["status"] == "performed":
            if not self._finish_rejected_delete_reservation(
                owner, second_reservation, "performed",
                attempt=2, device_operation_id=second.get("device_operation_id"),
            ):
                return {"stage": "rejected_delete", **_pause(
                    state, "rejected_delete_audit_failed", "chat")}
            self._bump("rejected_deleted")
            return self._rejected_delete_continue_after_finish(
                state, stage="rejected_deleted")
        evidence_ref2 = self._save_rejected_delete_evidence(
            "rejected_delete_retry")
        result = "unknown" if second["status"] == "unknown" else "not_performed"
        if not self._finish_rejected_delete_reservation(
            owner, second_reservation, result,
            attempt=2, device_operation_id=second.get("device_operation_id"),
            evidence_ref=evidence_ref2 or evidence_ref, reason=second.get("reason"),
        ):
            return {"stage": "rejected_delete", **_pause(
                state, "rejected_delete_audit_failed", "chat")}
        self._bump(
            "rejected_delete_unknown" if result == "unknown"
            else "rejected_delete_not_performed"
        )
        if result == "unknown":
            return self._continue_after_unknown_delete(state, "rejected_delete_unknown")
        return {"stage": "rejected_delete", **_pause(
            state, "rejected_delete_not_performed", "messages")}

    def return_list(self, state: UnreadGraphState) -> dict[str, Any]:
        """返回列表并读取一次视口，供紧邻的扫描或筛选恢复复用。

        继续扫描时读取带截图的列表（稍后由 ``scan_list`` 直接复用判定未读，
        避免返回后再读一次）；达到会话上限或筛选需重新应用时只读结构，把视口
        留给 ``restore_filter``/``apply_filter`` 复用。两类句柄都只是本进程随机
        短引用，列表/XML 不进入图状态或检查点。
        """

        self.r.drop_scratch(state.get("filter_listing_handle"))
        self.r.drop_scratch(state.get("messages_listing_handle"))
        self.r.drop_scratch(state.get("candidate_listing_handle"))
        limit_reached = (
            self.r.max_conversations is not None
            and int(state.get("conversation_attempts") or 0) >= self.r.max_conversations
        )
        try:
            before = self._take_return_to_before(state.get("conversation_key"))
            page, returned_xml = self._return_to_snapshot("messages", before=before)
            if page.kind != PageKind.MESSAGES:
                return {"stage": "return_list", **_pause(state, "return_to_messages_unconfirmed", page.kind.value)}
            listing = _read_message_list(
                self.r.ctx, self.r.actions, self.r.recovery, self.r.ui_recovery,
                include_screenshot=not limit_reached,
                before=(page, returned_xml) if isinstance(returned_xml, str) else None,
            )
        except _UnreadWorkflowPause as error:
            return {"stage": "return_list", **_pause(state, error.reason, error.page.value)}
        except BossActionError as error:
            return {"stage": "return_list", **_pause(state, error.reason, error.page.kind.value if error.page else None)}
        except records.RecordError as error:
            return {"stage": "return_list", **_pause(state, error.reason)}
        self._update_checkpoint(
            "list_ready",
            page_kind=PageKind.MESSAGES.value,
            current_filter_active=listing.filter_active,
            last_confirmed_action="read_message_list",
        )
        handle = self.r.put_scratch(listing)
        if limit_reached:
            # 达到会话上限也必须先回到列表再恢复筛选。
            self._mark_partial("conversation_limit_reached")
            return {
                "stage": "conversation_limit",
                "page_kind": PageKind.MESSAGES.value,
                "current_filter_active": listing.filter_active,
                "final_page": PageKind.MESSAGES.value,
                "candidate": None,
                "filter_listing_handle": handle,
                "messages_listing_handle": None,
                "candidate_listing_handle": None,
            }
        # 路由将在筛选被清除时转向 apply_filter：此时由 apply_filter 消费结构列表
        # 作为 before，不再把同一视口交给 scan_list，避免重复使用旧证据。
        will_apply_filter = (
            state.get("original_filter_active") is False and listing.filter_active is False
        )
        return {
            "stage": "messages_ready",
            "page_kind": PageKind.MESSAGES.value,
            "current_filter_active": listing.filter_active,
            "final_page": PageKind.MESSAGES.value,
            "candidate": None,
            "filter_listing_handle": handle,
            "messages_listing_handle": None if will_apply_filter else handle,
            "candidate_listing_handle": None,
        }

    def restore_filter(self, state: UnreadGraphState) -> dict[str, Any]:
        """优先复用拒绝跳过列表恢复筛选，清理两类句柄；仍见未处理未读则覆盖未证明。"""

        original = state.get("original_filter_active")
        touched = bool(state.get("filter_touched"))
        handles = (state.get("restore_filter_listing_handle"), state.get("filter_listing_handle"))
        cleared = {"restore_filter_listing_handle": None, "filter_listing_handle": None}
        before = None
        if touched and original is not True:
            for handle in handles:
                candidate = self.r.get_scratch(handle)
                if isinstance(candidate, ListPage):
                    before = candidate
                    break
        for handle in handles:
            self.r.drop_scratch(handle)
        if touched and original is not True:
            self.r.recovery["filter_restore"] = {"status": "attempted", "reason": None}
            try:
                listing = self.r.actions.restore_conversation_filter(
                    original_active=False, timeout_s=_timeout(self.r.ctx),
                    before=before if isinstance(before, ListPage) else None,
                )
            except BossActionError as error:
                self.r.recovery["filter_restore"] = {
                    "status": "failed", "reason": error.reason,
                    "effect_may_have_occurred": error.effect_may_have_occurred,
                }
                return {"stage": "restore_filter", **cleared, **_pause(state, "filter_restore_unconfirmed", error.page.kind.value if error.page else "messages")}
            except Exception as error:
                self.r.recovery["filter_restore"] = {
                    "status": "failed", "reason": type(error).__name__,
                }
                return {"stage": "restore_filter", **cleared, **_pause(state, "filter_restore_unconfirmed", "messages")}
            self.r.recovery["filter_restore"]["status"] = "restored"
            determinate = (
                isinstance(listing, ListPage) and listing.page is not None
                and listing.page.kind == PageKind.MESSAGES
                and listing.filter_active is False
            )
            if not self._visual_skip(determinate=determinate):
                frame = self._capture(state, "filter", "current", "筛选恢复后")
                if frame is None:
                    return {"stage": "restore_filter", **cleared, **_pause(state, "visual_frame_unavailable", "messages")}
                review = self._review(
                    review_point="unread_filter", stage="entry", frames=[frame],
                    target=None, label="filter_restore",
                )
                if review.observation is None or review.observation.observed_page != "filter_restored":
                    return {"stage": "restore_filter", **cleared, **_pause(state, "filter_restore_visual_unconfirmed", "messages")}
            max_conversations = getattr(self.r, "max_conversations", None)
            limit_reached = (
                max_conversations is not None
                and int(state.get("conversation_attempts") or 0) >= int(max_conversations)
            )
            leftover_unread = False
            if isinstance(listing, ListPage) and not limit_reached:
                handled = set(state.get("handled") or [])
                leftover_unread = any(
                    row.kind == ConversationKind.HR and row.unread is True
                    and _identity_key(row.ref) not in handled
                    and not self._already_answered(row.ref)
                    for row in listing.items
                )
            if leftover_unread:
                # 恢复“全部”后仍出现未处理的明确未读行：本轮未读扫描不完整，
                # 不报 completed，交由既有 partial 重试/停机合同保守处理。
                self._mark_partial("list_coverage_unproven")
            self.r.counts["filter_restored"] += 1
            self._update_checkpoint(
                "filter_restored",
                original_filter_active=original,
                current_filter_active=False,
                filter_touched=False,
                last_confirmed_action="restore_conversation_filter",
            )
            return (
                {"stage": "filter_restored", "filter_touched": False,
                 "current_filter_active": False, **cleared}
                | ({"coverage_unproven": True} if leftover_unread else {})
            )
        if original is True:
            self.r.recovery["filter_restore"] = {"status": "preserved", "reason": None}
        return {"stage": "filter_restored", **cleared}

    def _request_recovery(
        self, state: UnreadGraphState, target_stage: str, expected: str, reason: str,
    ) -> dict[str, Any]:
        """登记一次图内恢复请求；恢复成功后回到原业务节点。"""

        self.r.counts["recovery_events"] += 1
        return {
            "stage": "recovery_requested",
            "recover_stage": target_stage,
            "recover_expected_page": expected,
            "recover_reason": reason,
            "recover_device_failure": None,
            "terminal": None,
        }

    def _request_device_recovery(
        self, state: UnreadGraphState, target_stage: str, expected: str,
        error: BossActionError,
    ) -> dict[str, Any]:
        """仅为允许的只读/开会话阶段登记无副作用设备恢复。"""

        eligible = {
            "identify_page", "open_messages", "scan_list", "open_capture",
        }
        if (target_stage not in eligible or error.effect_may_have_occurred
                or error.reason == "device_busy"
                or error.reason.startswith("identity_")
                or self.r.ui_recovery.recovery_inflight
                or self.r.ui_recovery.action_count >= self.r.ui_recovery.budget
                or self.r.ctx.remaining_seconds() <= 0
                or not callable(getattr(self.r.actions, "capture_recovery_evidence", None))):
            return {"stage": target_stage, **_pause(
                state, error.reason, error.page.kind.value if error.page else None,
            )}
        recovery_target = state.get("conversation_key") or state.get("target_conversation") or "batch"
        recovery_key = f"device_retry:{target_stage}:{recovery_target}"
        if self.r.recovery.get(recovery_key):
            self.r.recovery["events"].append({
                "stage": target_stage, "failure_reason": error.reason,
                "action": None, "result": "retry_failed",
                "effect_may_have_occurred": False,
            })
            return {"stage": target_stage, **_pause(
                state, error.reason, error.page.kind.value if error.page else None,
            )}
        self.r.recovery["device_failure"] = {
            "stage": target_stage, "expected": expected, "reason": error.reason,
            "page_kind": error.page.kind.value if error.page else None,
            "effect_may_have_occurred": False,
        }
        return {
            **self._request_recovery(state, target_stage, expected, error.reason),
            "recover_device_failure": self.r.recovery["device_failure"],
        }

    def _request_known_modal_recovery(
        self, state: UnreadGraphState, target_stage: str, expected: str,
        error: BossActionError,
    ) -> dict[str, Any] | None:
        """只读 XML 采集失败时按已知防骗弹窗进入有界恢复；已尝试关闭仍未恢复则暂停。"""

        if error.reason not in MODAL_RECOVERY_ERROR_REASONS:
            return None
        ui_recovery = self.r.ui_recovery
        if isinstance(ui_recovery, UnreadRecovery) and ui_recovery.anti_fraud_dismissed:
            return {"stage": target_stage, **_pause(
                state, "recovery_xml_unavailable", expected,
            )}
        return self._request_recovery(state, target_stage, expected, error.reason)

    def recover(self, state: UnreadGraphState) -> dict[str, Any]:
        """执行一次有界单步恢复并把页面证据交回原步骤。"""

        expected = state.get("recover_expected_page") or "messages"
        target_stage = state.get("recover_stage") or "scan_list"
        reason = state.get("recover_reason") or "recovery_required"
        device_failure = state.get("recover_device_failure")
        if isinstance(device_failure, dict):
            capture_evidence = getattr(self.r.actions, "capture_recovery_evidence", None)
            if not callable(capture_evidence):
                return {"stage": "recover", **_pause(state, "recovery_evidence_unavailable")}
            try:
                evidence = capture_evidence(timeout_s=_timeout(self.r.ctx))
            except BossActionError as error:
                self.r.recovery["events"].append({
                    "stage": target_stage, "failure_reason": reason,
                    "action": None, "result": "evidence_failed",
                    "error_reason": error.reason,
                })
                return {"stage": "recover", **_pause(state, "recovery_evidence_failed")}
            expected_kind = PageKind(expected)
            prior_page = device_failure.get("page_kind")
            if evidence.page.kind != expected_kind or (
                prior_page is not None and evidence.page.kind.value != prior_page
            ):
                self.r.recovery["events"].append({
                    "stage": target_stage, "failure_reason": reason,
                    "action": None, "result": "stopped_page_changed",
                })
                return {"stage": "recover", **_pause(
                    state, "recovery_page_changed", evidence.page.kind.value,
                )}
            ui_recovery: UnreadRecovery = self.r.ui_recovery
            ui_recovery.evidence_count += 1
            ui_recovery.attempts += 1
            evidence_ref = save_evidence(
                ui_recovery.evidence_root, evidence,
                operation_id=self.r.ctx.operation_id,
                sequence=ui_recovery.evidence_count,
                stage=f"device_{target_stage}",
            )
            action, rejection = ui_recovery.device_failure_plan(
                evidence, stage=target_stage, reason=reason,
            )
            event = {
                "stage": target_stage, "failure_reason": reason,
                "action": action, "evidence_ref": evidence_ref,
                "result": "stopped" if action is None else "authorized",
            }
            self.r.recovery["events"].append(event)
            if action is None:
                return {"stage": "recover", **_pause(
                    state, rejection or "recovery_plan_no_action", evidence.page.kind.value,
                )}
            if action == "wait_reread":
                time.sleep(min(0.5, self.r.ctx.remaining_seconds()))
            ui_recovery.action_count += 1
            recovery_target = state.get("conversation_key") or state.get("target_conversation") or "batch"
            self.r.recovery[f"device_retry:{target_stage}:{recovery_target}"] = True
            self.r.recovery["device_failure"] = None
            return {
                "stage": "recovered", "recover_stage": None,
                "recover_expected_page": None, "recover_reason": None,
                "recover_device_failure": None,
                "recover_target_stage": target_stage,
            }
        try:
            expected_page = PageKind(expected)
        except ValueError:
            return {"stage": "recover", **_pause(state, "recovery_page_invalid", expected)}
        ref = _ref_from_state(state)
        outcome = self.r.ui_recovery.recover(
            expected_page=expected_page,
            accepted_pages=(expected_page, PageKind.CHAT, PageKind.MESSAGES),
            target=ref,
            stage=f"graph_{target_stage}",
            reason=reason,
        )
        self.r.counts["recovery_executed"] += 1
        if not outcome.recovered or outcome.page is None:
            return {
                "stage": "recover",
                **_pause(state, outcome.reason or "recovery_failed",
                         outcome.page.kind.value if outcome.page is not None else None),
            }
        return {
            "stage": "recovered",
            "page_kind": outcome.page.kind.value,
            "recover_stage": None,
            "recover_expected_page": None,
            "recover_reason": None,
            "recover_target_stage": target_stage,
        }

    def finalize(self, state: UnreadGraphState) -> dict[str, Any]:
        """由图生成批次终态并只在 completed/partial/failed 时关闭 operation。

        非暂停收尾先把本 operation 残留的 pending 观察收敛为 superseded；该 operation
        关闭后不会再用旧检查点续接，遗留 pending 只会让后续每批都报 unread_items_pending。
        unknown 观察仍保留待人工核对。
        """

        status = state.get("status") or "completed"
        reason = state.get("reason")
        if status == "paused" and reason is None:
            reason = state.get("pause_reason")
        if status != "paused" and self.r.counts.get("_status") == "partial":
            status = "partial"
            reason = reason or self.r.counts.get("_reason_text")
        if status != "paused":
            # 本 operation 已不可能再续接：把它残留的 pending 观察按 superseded 收敛，
            # 避免关闭后仍被 unresolved_unread_discoveries 计入 unread_items_pending。
            try:
                for row in records.unresolved_unread_discoveries(self.r.ctx.connection):
                    if row.get("operation_id") != self.r.ctx.operation_id:
                        continue
                    if row.get("action_result") != "pending":
                        # unknown 观察仍需保留待人工核对，不能随 operation 关闭改写。
                        continue
                    records.finish_unread_discovery(
                        self.r.ctx, int(row["decision_id"]), "superseded",
                    )
            except records.RecordError:
                return {"stage": "finalize", **_pause(
                    state, "unread_discovery_update_failed", state.get("page_kind"))}
        if status == "completed":
            try:
                unresolved = len(
                    records.unresolved_unread_discoveries(self.r.ctx.connection)
                )
            except records.RecordError:
                unresolved = 0
            if unresolved:
                status, reason = "partial", reason or "unread_items_pending"
        if status == "paused":
            self._update_checkpoint(
                "workflow_paused",
                pause_reason=reason or state.get("pause_reason"),
                original_filter_active=state.get("original_filter_active"),
                current_filter_active=state.get("current_filter_active"),
                filter_touched=state.get("filter_touched"),
            )
        else:
            try:
                self.r.checkpoint.resolve(reason)
            except Exception:
                status, reason = "paused", "checkpoint_write_failed"
                self._update_checkpoint("workflow_paused", pause_reason=reason)
        if status in {"completed", "partial", "failed", "paused"}:
            try:
                records.finalize_operation(
                    self.r.ctx,
                    status=status,
                    reason=reason,
                    completed=self.r.counts["replies_sent"],
                    detail={
                        "replies_sent": self.r.counts["replies_sent"],
                        "human_tasks_pending": records.pending_hr_followup_count(
                            self.r.ctx.connection
                        ),
                        "runtime_recovery": self.r.recovery,
                        "graph": True,
                    },
                )
            except Exception:
                status, reason = "failed", "operation_finalize_failed"
        counts = records.graph_action_counts(
            self.r.ctx.connection, self.r.ctx.operation_id
        )
        return {
            "stage": "finalized",
            "finished": True,
            "status": status,
            "reason": reason,
            "terminal": status,
            "action_counts": counts,
            "counts": self._counts(),
        }

