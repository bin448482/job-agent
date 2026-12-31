"""实现未读 HR 图的entry阶段节点。"""

from .helpers import *
from .nodes_base import _UnreadNodeBase

class _UnreadEntryNodes(_UnreadNodeBase):
    def admission(self, state: UnreadGraphState) -> dict[str, Any]:
        """无设备业务准入：核对未决回复/发现并恢复原筛选基准。"""

        try:
            pending = records.unresolved_unread_discoveries(self.r.ctx.connection)
            if any(item["action_result"] == "unknown" for item in pending):
                reason = "unresolved_discovery_requires_reconciliation"
                self._set_pause(reason)
                return {"stage": "admission", **_pause(state, reason)}
            previous = records.latest_unread_checkpoint(self.r.ctx.connection)
        except records.RecordError as error:
            self._set_pause(error.reason)
            return {"stage": "admission", **_pause(state, error.reason)}

        original = state.get("original_filter_active")
        current = state.get("current_filter_active")
        touched = bool(state.get("filter_touched"))
        pending_decision = state.get("pending_decision_id")
        if previous is not None:
            if original is None:
                original = previous.get("original_filter_active")
            if current is None:
                current = previous.get("current_filter_active")
            touched = bool(previous.get("filter_touched")) or touched
            if pending_decision is None:
                pending_decision = previous.get("pending_decision_id")
        target_decision = pending_decision
        if pending:
            pending.sort(
                key=lambda item: 0 if item["decision_id"] == target_decision else 1
            )
            pending_decision = int(pending[0]["decision_id"])
        entry_mode = "resume" if pending else "fresh"
        self._update_checkpoint(
            "workflow_start",
            original_filter_active=original,
            current_filter_active=current,
            filter_touched=touched,
            pause_reason=None,
        )
        return {
            "stage": "admitted",
            "entry_mode": entry_mode,
            "pending_decision_id": pending_decision,
            "original_filter_active": original,
            "current_filter_active": current,
            "filter_touched": touched,
            "terminal": None,
            "pause_reason": None,
            "status": "completed",
            "reason": None,
            "coverage_unproven": False,
            "seen_viewports": list(state.get("seen_viewports") or []),
            "observed_rows": list(state.get("observed_rows") or []),
            "handled": list(state.get("handled") or []),
            "top_authorized": any(self.r.authorize_actions.values()),
        }

    def read_foreground(self, state: UnreadGraphState) -> dict[str, Any]:
        """图的第一次设备读取：只读前台包与 Activity，不执行业务点击。"""

        try:
            foreground = self.r.actions.device.get_foreground_app(
                timeout_s=_timeout(self.r.ctx),
                parent_operation_id=self.r.ctx.operation_id,
            )
        except Exception:
            return {"stage": "foreground_read", **_pause(state, "foreground_unavailable")}
        package = getattr(foreground, "package", None)
        activity = getattr(foreground, "activity", None)
        if package == self.r.actions.boss_package:
            kind = "boss"
        elif package:
            kind = "other"
        else:
            kind = "unknown"
        update: dict[str, Any] = {
            "stage": "foreground_read",
            "foreground": kind,
            "foreground_package": package,
            "foreground_activity": activity,
        }
        if kind == "unknown":
            update.update(_pause(state, "foreground_unknown"))
        return update

    def switch_app(self, state: UnreadGraphState) -> dict[str, Any]:
        """在其他应用时启动 BOSS 并重新读取前台确认，失败零业务点击。"""

        attempts = int(state.get("switch_attempts") or 0)
        max_attempts = int(state.get("max_switch_attempts") or 2)
        if attempts >= max_attempts:
            return {"stage": "switch_app", **_pause(state, "foreground_switch_exhausted")}
        self._update_checkpoint("foreground_switch", last_confirmed_action="switch_to_boss")
        try:
            self.r.actions.enter_app(timeout_s=_timeout(self.r.ctx))
            foreground = self.r.actions.device.get_foreground_app(
                timeout_s=_timeout(self.r.ctx),
                parent_operation_id=self.r.ctx.operation_id,
            )
        except Exception:
            self.r.counts["switch_failures"] += 1
            return {
                "stage": "switch_app",
                "switch_attempts": attempts + 1,
                **_pause(state, "foreground_switch_failed"),
            }
        package = getattr(foreground, "package", None)
        activity = getattr(foreground, "activity", None)
        if package != self.r.actions.boss_package:
            self.r.counts["switch_failures"] += 1
            return {
                "stage": "switch_app",
                "switch_attempts": attempts + 1,
                "foreground": "other",
                "foreground_package": package,
                "foreground_activity": activity,
                **_pause(state, "foreground_switch_failed"),
            }
        self.r.counts["switched"] += 1
        return {
            "stage": "foreground_switched",
            "foreground": "boss",
            "foreground_package": package,
            "foreground_activity": activity,
            "switch_attempts": attempts + 1,
        }

    def identify_page(self, state: UnreadGraphState) -> dict[str, Any]:
        """确认 BOSS 前台后只读识页，按断点选择续接或新批次入口。"""

        self.r.drop_scratch(state.get("page_snapshot_handle"))
        try:
            page, ui_xml = self.r.actions.read_page_snapshot(timeout_s=_timeout(self.r.ctx))
        except BossActionError as error:
            if error.page is not None and error.page.kind == PageKind.DIALOG:
                return self._request_recovery(state, "identify_page", "messages", error.reason)
            modal = self._request_known_modal_recovery(
                state, "identify_page", "messages", error,
            )
            if modal is not None:
                return modal
            return self._request_device_recovery(state, "identify_page", "messages", error)
        except Exception:
            return {"stage": "identify_page", **_pause(state, "page_identify_unavailable")}
        if isinstance(self.r.ui_recovery, UnreadRecovery):
            self.r.ui_recovery.mark_anti_fraud_recovered(page)
        updated = {
            "stage": "page_identified", "page_kind": page.kind.value,
            "page_snapshot_handle": self.r.put_scratch((page, ui_xml)),
        }
        if page.kind in {PageKind.UNKNOWN, PageKind.LOGIN}:
            # 续跑时仍先尝试进入消息页；新批次也先导航。
            updated["page_kind"] = page.kind.value
        if page.kind == PageKind.DIALOG:
            surface = self._pending_surface(state)
            updated["surface_action"] = surface
        else:
            updated["surface_action"] = None
        self._update_checkpoint(
            "page_identified",
            page_kind=page.kind.value,
            foreground_activity=page.activity,
        )
        return updated

    def load_target(self, state: UnreadGraphState) -> dict[str, Any]:
        """从业务库加载显式目标并直接交给单会话采集，不读消息列表。"""

        key = state.get("target_conversation")
        if not isinstance(key, str) or not key.strip():
            return {"stage": "load_target", **_pause(state, "conversation_required")}
        try:
            ref = load_saved_conversation_ref(self.r.ctx.connection, key)
        except (records.RecordError, sqlite3.Error):
            ref = None
        if ref is None:
            return {"stage": "load_target", **_pause(state, "conversation_ref_unavailable", "messages")}
        if ref.identity_ambiguous or conversation_identity(ref) is None:
            return {"stage": "load_target", **_pause(state, "conversation_identity_ambiguous", "messages")}
        row = ConversationSummary(ref=ref, kind=ConversationKind.HR, unread=False)
        return {
            "stage": "target_ready",
            "candidate": _summary_payload(row),
            "target": target_payload(ref),
            "conversation_key": key,
        }

    def _pending_surface(self, state: UnreadGraphState) -> str | None:
        """识别当前弹窗是否属于已预留的顶部动作，供重启直接回到该步骤。"""

        conversation_key = state.get("conversation_key")
        if not isinstance(conversation_key, str):
            return None
        checks = {
            "resume": ("unread_resume",),
            "wechat": (EXCHANGE_ENTRY_TYPES["wechat"], EXCHANGE_CONFIRM_TYPES["wechat"]),
            "phone": (EXCHANGE_ENTRY_TYPES["phone"], EXCHANGE_CONFIRM_TYPES["phone"]),
        }
        for kind, action_types in checks.items():
            for action_type in action_types:
                try:
                    lease = self._latest(action_type, conversation_key)
                except records.RecordError:
                    continue
                if lease is not None and lease.state in {"reserved", "unknown"}:
                    return kind
        return None

    def open_messages(self, state: UnreadGraphState) -> dict[str, Any]:
        """导航到消息页，只读筛选入口和行身份结构，固定本轮原筛选基准。"""

        snapshot = self.r.get_scratch(state.get("page_snapshot_handle"))
        self.r.drop_scratch(state.get("page_snapshot_handle"))
        if not (isinstance(snapshot, tuple) and len(snapshot) == 2
                and isinstance(snapshot[0], PageState)
                and (snapshot[1] is None or isinstance(snapshot[1], str))):
            snapshot = None
        self.r.drop_scratch(state.get("filter_listing_handle"))
        try:
            listing = self.r.take_prefetched_listing() if state.get("abandon_reason") == "resume_stale_answered" else None
            if listing is None:
                page = _open_messages_with_recovery(
                    self.r.ctx, self.r.actions, self.r.ui_recovery, None, before=snapshot,
                )
                if page.kind != PageKind.MESSAGES:
                    return {"stage": "open_messages", **_pause(state, "messages_navigation_unconfirmed", page.kind.value)}
                if isinstance(self.r.ui_recovery, UnreadRecovery):
                    self.r.ui_recovery.mark_anti_fraud_recovered(page)
                listing = _read_message_list(
                    self.r.ctx, self.r.actions, self.r.recovery, self.r.ui_recovery,
                    include_screenshot=False,
                )
        except _UnreadWorkflowPause as error:
            return {"stage": "open_messages", **_pause(state, error.reason, error.page.value)}
        except BossActionError as error:
            if error.page is not None and error.page.kind == PageKind.DIALOG:
                return self._request_recovery(state, "open_messages", "messages", error.reason)
            modal = self._request_known_modal_recovery(
                state, "open_messages", "messages", error,
            )
            if modal is not None:
                return modal
            return self._request_device_recovery(state, "open_messages", "messages", error)
        except records.RecordError as error:
            return {"stage": "open_messages", **_pause(state, error.reason)}
        original = state.get("original_filter_active")
        if original is None:
            original = listing.filter_active
        self._update_checkpoint(
            "list_ready",
            page_kind=PageKind.MESSAGES.value,
            original_filter_active=original,
            current_filter_active=listing.filter_active,
            filter_touched=bool(state.get("filter_touched")),
            last_confirmed_action="read_message_list",
        )
        return {
            "stage": "messages_ready",
            "page_snapshot_handle": None,
            "filter_listing_handle": self.r.put_scratch(listing),
            "filter_control_absent": "filter_control_absent" in listing.status_evidence,
            "scan_direction": "down",
            "page_kind": PageKind.MESSAGES.value,
            "original_filter_active": original,
            "current_filter_active": listing.filter_active,
            "final_page": PageKind.MESSAGES.value,
        }

    def apply_filter(self, state: UnreadGraphState) -> dict[str, Any]:
        """按原筛选基准应用未读筛选；fallback 下结构确定即跳过视觉，always 全量审核。"""

        before = self.r.get_scratch(state.get("filter_listing_handle"))
        self.r.drop_scratch(state.get("filter_listing_handle"))
        # 返回列表交接的扫描句柄由 apply_filter 接手重新应用筛选，不再用于扫描。
        self.r.drop_scratch(state.get("messages_listing_handle"))
        self.r.drop_scratch(state.get("candidate_listing_handle"))
        if not isinstance(before, ListPage):
            before = None
        original = state.get("original_filter_active")
        if state.get("filter_control_absent") and not state.get("filter_touched") and original is not True:
            updated = {"stage": "list_ready"}
        elif original is None:
            updated = {"stage": "apply_filter", **_pause(state, "filter_state_unavailable", "messages")}
        elif original is True:
            if self._leftover_unread_filter():
                # 上次运行由本工作流留下未读筛选：按“本次已应用”继续完整扫描，
                # 结束时恢复为未筛选；用户自定义筛选仍走原保留路径。
                self.r.recovery["filter_restore"] = {"status": "pending", "reason": None}
                self._bump("cleared_preexisting_filter")
                updated = {
                    "stage": "filter_applied",
                    "original_filter_active": False,
                    "current_filter_active": True,
                    "filter_touched": True,
                }
                if before is not None:
                    self.r.stash_prefetched_listing(before)
            else:
                updated = self._preserve_existing_filter(state, state.get("filter_touched"))
        elif state.get("filter_touched"):
            updated = {"stage": "filter_applied"}
        else:
            updated = self._apply_unread_filter(state, original, listing_before=before)
        if (state.get("abandon_reason") == "resume_stale_answered" and before is not None
                and updated.get("stage") in {"list_ready", "filter_applied"}
                and (state.get("filter_control_absent") or state.get("filter_touched")
                     or (original is True and self._visual_mode() != "always"))):
            self.r.stash_prefetched_listing(before)
        return {
            **updated, "filter_listing_handle": None, "abandon_reason": None,
            "messages_listing_handle": None, "candidate_listing_handle": None,
        }

    def _leftover_unread_filter(self) -> bool:
        """仅当最近一次断点记录显示“本工作流把原未筛选留成了筛选”时返回 True。"""

        try:
            last = records.latest_unread_checkpoint_any(self.r.ctx.connection)
        except Exception:  # noqa: BLE001 - 查询失败按用户自定义筛选处理
            return False
        return bool(
            last is not None
            and last.get("original_filter_active") is False
            and last.get("current_filter_active") is True
        )

    def _preserve_existing_filter(
        self, state: UnreadGraphState, touched: Any,
    ) -> dict[str, Any]:
        """原筛选保持受限：fallback 下列表状态已是结构证据，直接跳过视觉。"""

        if self._visual_skip(determinate=True):
            self.r.recovery["filter_restore"] = {"status": "preserved", "reason": None}
            self._mark_partial("preexisting_filter_scope_limited")
            return {
                "stage": "filter_applied",
                "current_filter_active": True,
                "filter_touched": bool(touched),
            }
        frame = self._capture(state, "filter", "current", "原筛选保持")
        if frame is None:
            return {"stage": "apply_filter", **_pause(state, "visual_frame_unavailable", "messages")}
        review, listing = self._filter_review_with_scan(
            frames=[frame], stage="entry", label="filter_entry",
        )
        if (review is None or getattr(review, "observation", None) is None
                or review.observation.observed_page not in {"filter_applied", "filter_restored"}):
            return {"stage": "apply_filter", **_pause(state, "filter_visual_not_confirmed", "messages")}
        # 仅当紧随其后进入 scan_list（非 resume 续接）时才复用并发读到的列表，避免陈旧缓存。
        if listing is not None and state.get("entry_mode") != "resume":
            self.r.stash_prefetched_listing(listing)
        self.r.recovery["filter_restore"] = {"status": "preserved", "reason": None}
        self._mark_partial("preexisting_filter_scope_limited")
        return {
            "stage": "filter_applied",
            "current_filter_active": True,
            "filter_touched": bool(touched),
        }

    def _apply_unread_filter(
        self, state: UnreadGraphState, original: bool,
        *, listing_before: ListPage | None = None,
    ) -> dict[str, Any]:
        """应用未读筛选：set_conversation_filter 确认即结构确定；always 另做审核与并发读列表。"""

        need_visual = self._visual_mode() == "always"
        before = None
        if need_visual:
            before = self._capture(state, "filter", "before", "应用未读筛选前")
            if before is None:
                return {"stage": "apply_filter", **_pause(state, "visual_frame_unavailable", "messages")}
        try:
            listing = self.r.actions.set_conversation_filter(
                "unread", timeout_s=_timeout(self.r.ctx), before=listing_before,
            )
        except BossActionError as error:
            if error.reason == "filter_option_unavailable":
                self._capture(state, "filter_panel", "current", "未找到未读选项的筛选页")
            if (error.reason == "target_unavailable" and error.page
                    and error.page.kind == PageKind.MESSAGES):
                try:
                    listing = self.r.actions.read_conversation_list(timeout_s=_timeout(self.r.ctx))
                except BossActionError as read_error:
                    return {"stage": "apply_filter", **_pause(
                        state, read_error.reason, "messages")}
                if "filter_control_absent" in listing.status_evidence:
                    return {
                        "stage": "list_ready", "current_filter_active": listing.filter_active,
                        "filter_control_absent": True, "scan_direction": "down",
                        "seen_viewports": [],
                    }
            return {"stage": "apply_filter", **_pause(state, error.reason, error.page.kind.value if error.page else "messages")}
        if listing.filter_active is not True or listing.filter_mode != "unread":
            return {"stage": "apply_filter", **_pause(state, "unread_filter_unconfirmed", "messages")}
        if not need_visual:
            # 结构确定：控件文本与列表状态一致，跳过视觉模型。
            self._visual_skip(determinate=True)
            if state.get("entry_mode") != "resume":
                self.r.stash_prefetched_listing(listing)
        else:
            after = self._capture(state, "filter", "after", "应用未读筛选后")
            if after is None:
                return {"stage": "apply_filter", **_pause(state, "visual_frame_unavailable", "messages")}
            review, scan_listing = self._filter_review_with_scan(
                frames=[_recast(before, "before", "应用前"), after],
                stage="apply_check", label="filter_apply",
            )
            if review is None or review.route != "proceed":
                return {"stage": "apply_filter", **_pause(state, "filter_visual_not_confirmed", "messages")}
            # 仅当紧随其后进入 scan_list（非 resume 续接）时才复用并发读到的列表。
            if scan_listing is not None and state.get("entry_mode") != "resume":
                self.r.stash_prefetched_listing(scan_listing)
        self.r.counts["filter_applied"] += 1
        self._update_checkpoint(
            "filter_applied",
            original_filter_active=original,
            current_filter_active=True,
            filter_touched=True,
            last_confirmed_action="conversation_filter",
        )
        return {
            "stage": "filter_applied",
            "current_filter_active": True,
            "filter_touched": True,
        }

    def scan_list(self, state: UnreadGraphState) -> dict[str, Any]:
        """读取当前列表并挑选下一个未读 HR；未读筛选下接受红点 unknown 行，无候选时按边界滚动。"""

        if (
            self.r.max_conversations is not None
            and int(state.get("conversation_attempts") or 0) >= self.r.max_conversations
        ):
            self._mark_partial("conversation_limit_reached")
            return {"stage": "conversation_limit", "candidate": None}
        self.r.drop_scratch(state.get("candidate_listing_handle"))
        filter_handle = state.get("filter_listing_handle")
        messages_handle = state.get("messages_listing_handle")
        listing = None
        if state.get("stage") in {"filter_applied", "list_ready"}:
            # 刚应用筛选：消费动作已确认或审核期间读到的列表，避免重复读取。
            take = getattr(self.r, "take_prefetched_listing", None)
            listing = take() if callable(take) else None
        elif state.get("stage") == "messages_ready" and isinstance(messages_handle, str):
            # 返回列表时已读取带截图视口：直接复用判定未读，避免返回后再读一次。
            candidate = self.r.get_scratch(messages_handle)
            if isinstance(candidate, ListPage):
                listing = candidate
        # 后续扫描可能滚动或改变筛选，释放返回/筛选阶段的旧句柄，不复用于收尾。
        self.r.drop_scratch(filter_handle)
        self.r.drop_scratch(messages_handle)
        if listing is None:
            try:
                listing = _read_message_list(
                    self.r.ctx, self.r.actions, self.r.recovery, self.r.ui_recovery
                )
            except _UnreadWorkflowPause as error:
                return {"stage": "scan_list", **_pause(state, error.reason, error.page.value)}
            except BossActionError as error:
                if error.page is not None and error.page.kind == PageKind.DIALOG:
                    return self._request_recovery(state, "scan_list", "messages", error.reason)
                modal = self._request_known_modal_recovery(
                    state, "scan_list", "messages", error,
                )
                if modal is not None:
                    return modal
                return self._request_device_recovery(state, "scan_list", "messages", error)
            except records.RecordError as error:
                return {"stage": "scan_list", **_pause(state, error.reason)}

        manual_scan = state.get("filter_control_absent", False)
        if manual_scan and "filter_control_absent" not in listing.status_evidence:
            return {"stage": "filter_reappeared", "filter_control_absent": False,
                    "original_filter_active": listing.filter_active, "candidate": None,
                    "seen_viewports": []}
        handled = set(state.get("handled") or [])
        unread_filtered = (
            getattr(listing, "filter_active", None) is True
            and getattr(listing, "filter_mode", None) == "unread"
        )
        # 未读筛选已激活时，只有明确已读（unread=False）的未处理 HR 行、裁切未证明
        # 行或动作层标记的旧列表矛盾才证明筛选未生效/覆盖不完整；此时宁可报覆盖
        # 未证明也不静默完成。
        if unread_filtered and (
            "filter_content_unconfirmed" in getattr(listing, "status_evidence", ())
            or any(
                row.kind == ConversationKind.HR
                and _identity_key(row.ref) not in handled
                and (
                    row.unread is False
                    or "row_incomplete_or_clipped" in row.row_evidence
                )
                for row in listing.items
            )
        ):
            self._mark_partial("list_coverage_unproven")
            return {
                "stage": "list_coverage_unproven",
                "coverage_unproven": True,
                "candidate": None,
                "page_kind": PageKind.MESSAGES.value,
                "filter_listing_handle": None,
                "messages_listing_handle": None,
                "candidate_listing_handle": None,
            }
        observed = set(state.get("observed_rows") or [])
        for row in listing.items:
            key = _identity_key(row.ref)
            row_key = key or f"row:{hash(tuple(row.raw_labels))}"
            if row_key not in observed:
                observed.add(row_key)
                if row.kind == ConversationKind.SYSTEM:
                    self.r.counts["system_skipped"] += 1
                elif row.kind == ConversationKind.UNKNOWN:
                    self.r.counts["unknown_skipped"] += 1
                elif (
                    row.kind == ConversationKind.HR
                    and (row.unread is True or (unread_filtered and row.unread is None))
                    and self._already_answered(row.ref)
                ):
                    self.r.counts["already_answered_skipped"] += 1

        def _unread_candidate(row: Any) -> bool:
            """判断行是否应作为未读候选打开；未读筛选下接受红点未证实的 HR 行。"""

            if row.kind != ConversationKind.HR:
                return False
            if "row_incomplete_or_clipped" in row.row_evidence:
                return False
            if unread_filtered:
                return row.unread is not False
            return row.unread is True

        candidate = next(
            (
                row for row in listing.items
                if _unread_candidate(row)
                and _identity_key(row.ref) not in handled
                and not self._already_answered(row.ref)
            ),
            None,
        )
        update: dict[str, Any] = {
            "stage": "list_scanned",
            "observed_rows": sorted(observed),
            "page_kind": PageKind.MESSAGES.value,
            "filter_listing_handle": None,
            "messages_listing_handle": None,
            "candidate_listing_handle": None,
        }
        if candidate is not None:
            if candidate.ref.identity_ambiguous or _identity_key(candidate.ref) is None:
                return {"stage": "scan_list", **_pause(state, "conversation_identity_ambiguous", "messages")}
            self._update_checkpoint(
                "open_target",
                target=target_payload(candidate.ref),
                page_kind=PageKind.MESSAGES.value,
                last_confirmed_action="select_unread_target",
            )
            update["candidate"] = _summary_payload(candidate)
            # 把本屏已核对的列表交给 open_capture 复用打开下一会话；只存本进程句柄。
            update["candidate_listing_handle"] = self.r.put_scratch(listing)
            return update
        update["candidate"] = None
        direction = state.get("scan_direction", "down")
        boundary = listing.top_reached if direction == "up" else listing.bottom_reached
        if boundary is True:
            if manual_scan and direction == "down" and not listing.top_reached:
                return {**update, "scan_direction": "up", "seen_viewports": []}
            update["stage"] = "list_exhausted"
            update["coverage_unproven"] = False
            update["scan_direction"] = direction
            return update
        if (
            (not manual_scan and listing.bottom_reached is None)
            or not listing.viewport_id
            or listing.viewport_id in set(state.get("seen_viewports") or [])
        ):
            self._mark_partial("list_coverage_unproven")
            update.update({"stage": "list_coverage_unproven", "coverage_unproven": True})
            return update
        update["seen_viewports"] = [*(state.get("seen_viewports") or []), listing.viewport_id][-60:]
        return update

    def scroll_list(self, state: UnreadGraphState) -> dict[str, Any]:
        """逐屏查找未读；短列表无滚动且方向边界已证明时收束，否则再查另一侧。"""

        direction = state.get("scan_direction", "down")
        try:
            listing = self.r.actions.scroll_conversations(
                direction, timeout_s=_timeout(self.r.ctx)
            )
        except BossActionError as error:
            return {"stage": "scroll_list", **_pause(state, error.reason, error.page.kind.value if error.page else "messages")}
        if listing.changed is not True:
            if state.get("filter_control_absent"):
                if direction == "down":
                    if listing.bottom_reached is True:
                        # 向下无变化且页脚/底部边界可见：向下方向已到该侧边界。
                        return {
                            "stage": "list_exhausted",
                            "coverage_unproven": False,
                            "scan_direction": "down",
                        }
                    # 向下未到底：反向向上检查起始视口上方是否还有隐藏行。
                    return {
                        "stage": "list_scrolled",
                        "scan_direction": "up",
                        "seen_viewports": [],
                    }
                if direction == "up" and listing.top_reached is True:
                    # 短列表整页含顶部标记仍可见且向上无变化：上方无可滚动隐藏行，
                    # 所有行已观察，按该方向边界正常完成扫描。
                    return {
                        "stage": "list_exhausted",
                        "coverage_unproven": False,
                        "scan_direction": "up",
                    }
            self._mark_partial("list_scroll_no_progress")
            return {
                "stage": "list_scroll_no_progress",
                "coverage_unproven": True,
                "scan_direction": direction,
            }
        return {"stage": "list_scrolled"}

