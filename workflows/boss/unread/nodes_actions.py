"""实现未读 HR 图的actions阶段节点。"""

from .helpers import *
from .nodes_base import _UnreadNodeBase

class _UnreadActionNodes(_UnreadNodeBase):
    def _decision_prefetch(
        self, owner: RunContext, capture: dict[str, Any],
    ) -> dict[str, Any]:
        """串行预取 HR 意图判断所需的数据库事实，供并行只读分支使用。

        业务库连接为默认 ``check_same_thread=True``，并行分支在工作线程中不得
        读取；因此 ``hr_reply_state`` 与 ``previous_hr_decision`` 只在串行节点
        取值放入本进程结果存储，``infer_hr_intent`` 只用这些事实计算。
        """

        keys = capture.get("inbound_keys") or []
        conversation_key = capture.get("conversation_key")
        # 顶部动作是否已全部完成只依赖业务库既有记录，串行计算一次供并行分支使用；
        # 缺失/非法句柄一律按未完成处理，保留原有联合审核路径。
        settled = (
            self._top_actions_settled(conversation_key)
            if isinstance(conversation_key, str) else False
        )
        if capture.get("result") != "performed" or not keys or not conversation_key:
            return {
                "message_key": None, "reply_state": None, "previous": None,
                "top_actions_settled": settled,
            }
        message_key = keys[-1]
        try:
            return {
                "message_key": message_key,
                "reply_state": records.hr_reply_state(owner.connection, message_key),
                "previous": records.previous_hr_decision(owner.connection, message_key),
                "material": records.load_hr_decision_material(
                    owner.connection, capture["conversation_key"]),
                "top_actions_settled": settled,
            }
        except records.RecordError as error:
            return {"error": error.reason, "top_actions_settled": settled}

    def _decision_result(
        self, owner: RunContext, capture: dict[str, Any], ref: ConversationRef,
        *, prefetch: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """只读计算 HR 意图与回复策略，返回私有结果与不可逆随机句柄。

        含聊天正文的模型参数、回复草稿和等待话术只写入本进程结果存储；返回
        给图状态的字段只有状态、路由、回复模式、目标消息键和句柄。传入
        ``prefetch`` 时不访问业务库连接，供并行分支安全调用。
        """

        keys = capture.get("inbound_keys") or []
        if capture.get("result") != "performed" or not keys or not capture.get("conversation_key"):
            return {"status": "skip", "route": "none", "reason": "capture_needs_review"}
        message_key = keys[-1]
        try:
            if prefetch is not None:
                if prefetch.get("error"):
                    return {"status": "error", "route": "pause", "reason": prefetch["error"]}
                reply_state = prefetch.get("reply_state")
            else:
                reply_state = records.hr_reply_state(owner.connection, message_key)
            if reply_state == "performed":
                return {
                    "status": "ok", "route": "proceed", "reason": None,
                    "already_answered": True, "response_mode": "none",
                    "target_message_key": message_key,
                }
            previous = (
                prefetch.get("previous") if prefetch is not None
                else records.previous_hr_decision(owner.connection, message_key)
            )
            # 消息键相同也可能有新的出站内容或补读到不同历史，按模型所见快照复用决定。
            model_context = [capture.get(key) for key in (
                "history_messages", "messages", "scope", "latest_tail_visible",
                "history_start_visible", "missing_or_truncated",
            )]
            if prefetch is not None and isinstance(prefetch.get("material"), dict):
                model_context.append(prefetch["material"])
            context_digest = hashlib.sha256(json.dumps(model_context, sort_keys=True).encode()).hexdigest()
            prior_params = (previous or {}).get("payload", {}).get("parameters", {})
            if prior_params.get("context_digest") != context_digest:
                loaded = _capture_view(capture, ref, prefetch.get("material") if prefetch else None)
                view, origins = loaded if isinstance(loaded, tuple) else (loaded, {})
                parameters, decision_text = _model_result(
                    view, self.r.profile, self.r.settings, message_key,
                    _disclosure_status(capture, self.r.profile),
                    transport=self.r.transport, prompt_dir=self.r.prompt_dir,
                    decision_adapter=self.r.decision_adapter,
                    message_origins=origins,
                    job_context=(prefetch.get("material") or {}).get("job_context") if prefetch else None,
                )
                parameters["context_digest"] = context_digest
            else:
                parameters, decision_text = _previous_decision(previous)
        except records.RecordError as error:
            return {"status": "error", "route": "pause", "reason": error.reason}
        except Exception:
            return {"status": "error", "route": "pause", "reason": "hr_decision_unavailable"}

        if parameters.get("model_error_code"):
            return {"status": "error", "route": "pause", "reason": parameters["model_error_code"]}
        # 把决定是否跳过顶部三动作固化为审计参数，供持久化节点与跨运行复用读取；
        # 低于本机薪资底线时该值为真，路由必须绕开全部顶部入口。
        parameters = {**parameters, "skip_top_actions": _skip_top_actions(parameters)}
        mode = parameters.get("response_mode")
        reason_codes = parameters.get("human_reason_codes") or ["other_review_required"]
        if (
            not isinstance(reason_codes, list)
            or not all(isinstance(code, str) for code in reason_codes)
            or mode not in {"draft", "none", "human_review", "intent_and_todo_only", "decision_pending"}
        ):
            return {"status": "error", "route": "pause", "reason": "hr_response_mode_invalid"}

        confirmation_pending = _action_confirmation_required(parameters)
        if confirmation_pending:
            parameters = {**parameters, "action_confirmation_pending": True}

        reply_text = decision_text if mode == "draft" else None
        if (
            mode in {"human_review", "intent_and_todo_only"}
            and self.r.authorize_replies
        ):
            try:
                holding = self.r.holding_adapter(
                    self.r.profile, message_key, reason_codes, self.r.settings,
                    transport=self.r.transport, prompt_dir=self.r.prompt_dir,
                )
            except Exception:
                holding = None
            if holding is not None and getattr(holding, "valid", False):
                reply_text = holding.text
                parameters = {**parameters, "holding_fallback": bool(holding.used_fallback)}
            else:
                parameters = {
                    **parameters,
                    "holding_error_code": getattr(holding, "error_code", None) or "holding_unavailable",
                }

        handle = self.r.put_scratch({
            "message_key": message_key,
            "parameters": parameters,
            "reply_text": reply_text,
            "decision_text": decision_text,
            "mode": mode,
        })
        return {
            "status": "ok", "route": "proceed", "reason": None,
            "response_mode": mode, "result_handle": handle,
            "target_message_key": message_key,
        }

    def _reconcile_already_answered(self, owner: RunContext, message_key: Any) -> None:
        """已答对账：有已存出站时关闭该会话在出站前的 pending 待办。"""

        if not isinstance(message_key, str) or not message_key:
            return
        outbound = records.latest_outbound_for_message(owner.connection, message_key)
        if outbound is None:
            return
        records.reconcile_pending_followups_after_outbound(
            owner, conversation_key=outbound["conversation_key"],
            outbound_message_key=outbound["message_key"],
            outbound_observed_at=outbound["observed_at"],
        )

    def _already_answered(self, ref: Any) -> bool:
        """扫描去重：库中已答复且预览未变时跳过打开；查询失败保守不跳过。"""

        try:
            return bool(records.conversation_already_answered(self.r.ctx.connection, ref))
        except Exception:  # noqa: BLE001 - 去重查询失败时按原流程打开核对
            return False

    def _persist_decision(
        self, state: UnreadGraphState, owner: RunContext, capture: dict[str, Any],
    ) -> dict[str, Any]:
        """串行保存 HR 决定与人工待办并更新计数与断点；只消费私有结果句柄。"""

        result = state.get("hr_decision_result") or {}
        if result.get("already_answered"):
            try:
                self._reconcile_already_answered(
                    owner, result.get("target_message_key") or capture.get("target_message_key"))
            except records.RecordError as error:
                return {"stage": "decide", **_pause(state, error.reason, "chat")}
            return {
                "stage": "decided",
                "decision_saved": False,
                "skip_top_actions": False,
                "reply_text_present": False,
                "response_mode": "none",
                "intent": None,
                "pending_finish_result": "performed",
                "finish_leave_open": False,
                "target_message_key": result.get("target_message_key"),
            }
        handle = result.get("result_handle")
        scratch = self.r.get_scratch(handle)
        if not isinstance(scratch, dict):
            return {"stage": "decide", **_pause(state, "captured_context_unavailable", "chat")}
        message_key = scratch["message_key"]
        parameters = scratch["parameters"]
        reply_text = scratch["reply_text"]
        decision_text = scratch["decision_text"]
        mode = scratch["mode"]
        authorized = bool(self.r.authorize_replies and reply_text and mode != "decision_pending")
        try:
            audit = _decision_record(
                message_key=message_key,
                authorized=authorized,
                parameters=parameters,
                reply_text=reply_text,
            )
            records.save_hr_decision(owner, message_key, audit, reply_text)
        except records.RecordError as error:
            return {"stage": "decide", **_pause(state, error.reason, "chat")}
        self.r.counts["decisions"] += 1
        missing_keys = parameters.get("missing_fact_keys")
        pending_keys = getattr(self.r, "pending_fact_keys", None)
        if isinstance(missing_keys, list) and isinstance(pending_keys, set):
            collected = {
                key for key in missing_keys if isinstance(key, str) and key
            }
            lock = getattr(self.r, "scratch_lock", None)
            if lock is None:
                pending_keys.update(collected)
            else:
                with lock:
                    pending_keys.update(collected)
        skip_top = _skip_top_actions(parameters)
        if skip_top and not state.get("skip_top_actions"):
            # 按会话去重：同一会话因新入站重新判定时不再重复计入本次运行。
            self._bump("skipped_below_floor")
        self._update_checkpoint(
            "decision_saved",
            pending_decision_id=state.get("pending_decision_id"),
            target_message_key=message_key,
            last_confirmed_action="decision_saved",
        )
        confirmation_pending = parameters.get("action_confirmation_pending") is True
        needs_task = (not confirmation_pending) and (
            parameters.get("todo_required") is True or mode in {
            "human_review", "intent_and_todo_only", "decision_pending",
            }
        )
        if needs_task:
            try:
                task = _task_record(
                    message_key, records.hr_evidence(owner.connection, message_key)["content"],
                    parameters,
                    decision_text if mode in {"human_review", "decision_pending"} else None,
                )
                _, created = records.save_hr_followup(owner, message_key, task)
                self.r.counts["human_tasks_created"] += int(created)
            except records.RecordError as error:
                return {"stage": "decide", **_pause(state, error.reason, "chat")}
        intent = str(parameters.get("intent") or "uncertain")
        self.r.drop_scratch(handle)
        return {
            "stage": "decided",
            "decision_saved": True,
            "skip_top_actions": skip_top,
            "response_mode": mode,
            "intent": intent,
            "action_confirmation_pending": confirmation_pending,
            "reply_text_present": bool(reply_text),
            "target_message_key": message_key,
            "pending_finish_result": capture.get("result"),
            "finish_leave_open": False,
        }

    def decide(self, state: UnreadGraphState) -> dict[str, Any]:
        """从已保存的采集快照构造上下文并保存 HR 意图与回复决定。

        仅用于旧检查点与回复重采集后的续判；新批次主路径经只读分支与串行
        持久化节点完成同一件事。
        """

        owner = self.r.owner_ctx(state)
        capture_key = state.get("capture_key")
        if not isinstance(capture_key, str):
            return {"stage": "decide", **_pause(state, "captured_context_unavailable", "chat")}
        capture = records.load_hr_capture(owner.connection, capture_key)
        if capture is None:
            return {"stage": "decide", **_pause(state, "captured_context_unavailable", "chat")}
        ref = _ref_from_state(state)
        if ref is None:
            return {"stage": "decide", **_pause(state, "conversation_identity_unavailable", "chat")}
        result = self._decision_result(owner, capture, ref)
        if result.get("status") != "ok":
            return {"stage": "decide", **_pause(
                state, result.get("reason") or "hr_decision_unavailable", "chat")}
        return self._persist_decision({**state, "hr_decision_result": result}, owner, capture)

    @_timed("resume")
    def resume_action(self, state: UnreadGraphState) -> dict[str, Any]:
        """发简历：入口可辨即可执行一次；已有对勾或不可判读不点击。"""

        return self._top_action(state, "resume")

    @_timed("wechat")
    def wechat_action(self, state: UnreadGraphState) -> dict[str, Any]:
        """换微信：入口→确认框→返回后请求中分别审核。"""

        return self._top_action(state, "wechat")

    @_timed("phone")
    def phone_action(self, state: UnreadGraphState) -> dict[str, Any]:
        """换电话：与微信相邻时钟分离判断，按电话动作单独记账。"""

        return self._top_action(state, "phone")

    def _top_action(self, state: UnreadGraphState, kind: str) -> dict[str, Any]:
        """按会话+动作类型去重并执行一次顶部动作，未知只观察不重放。

        首次尝试（无任何既有动作预留）优先消费本次联合审核的三入口状态，用同一帧
        判定本入口可执行/跳过/保持；已有预留、或联合审核因前一动作改变了页面而失效时
        回退到各入口自己的重新采集与审核，避免用陈旧授权点击。
        """

        authorized = bool(self.r.authorize_actions.get(kind, False))
        ref = _ref_from_state(state)
        conversation_key = state.get("conversation_key")
        if ref is None or not conversation_key:
            return {"stage": f"{kind}_action", **_pause(state, "conversation_identity_unavailable", "chat")}
        if not authorized:
            self.r.counts[f"{kind}_not_authorized"] += 1
            return {"stage": f"{kind}_action", f"{kind}_state": "not_authorized"}
        structural = self._read_structural_top_entry(state, ref, kind)
        if structural in {"requested", "done"}:
            if kind == "resume":
                return self._record_resume_skip(state, ref, conversation_key)
            return self._record_exchange_skip(state, ref, conversation_key, kind, None, None)
        if structural == "executable":
            if kind == "resume":
                return self._start_resume(state, ref, conversation_key)
            return self._start_exchange_entry(state, ref, conversation_key, kind)
        cache = self.r.get_top_entries(conversation_key)
        if isinstance(cache, dict) and cache.get("overall_route") != "proceed":
            # 整体联合结论非 proceed：三入口全部保持现场，不得改走单入口审核绕开。
            self._bump(f"{kind}_joint_hold")
            return self._continue_unconfirmed_top_entries(state, kind)
        joint = self._fresh_joint_entry(state, kind, conversation_key)
        if joint is not None:
            applied = self._apply_joint_entry(state, ref, conversation_key, kind, joint)
            if applied is not None:
                return applied
            # 联合审核已有结论但该入口证据失效：保持现场，不降级为单入口审核。
            self._bump(f"{kind}_joint_hold")
            return self._continue_unconfirmed_top_entries(state, kind)
        if kind == "resume":
            return self._run_resume(state, ref, conversation_key)
        return self._run_exchange(state, ref, conversation_key, kind)

    def _continue_unconfirmed_top_entries(
        self, state: UnreadGraphState, kind: str,
    ) -> dict[str, Any]:
        """保留联合审核现场并跳过本会话剩余动作，后续从列表继续。"""

        return {
            "stage": f"{kind}_action", f"{kind}_state": "unknown",
            "skip_conversation": True, "preserve_pending": True,
            "pending_finish_result": "needs_review",
        }

    def _take_top_action_before(
        self, conversation_key: str, kind: str,
    ) -> RecoveryEvidence | None:
        """取出结构检查为本次会话+动作暂存的同页证据；不匹配或非配对证据返回 None。"""

        stashed = getattr(self.r, "top_action_before", None)
        if (
            isinstance(stashed, tuple) and len(stashed) == 3
            and stashed[0] == conversation_key and stashed[1] == kind
        ):
            self.r.top_action_before = None
            if isinstance(stashed[2], RecoveryEvidence):
                return stashed[2]
        return None

    def _structural_action_evidence(
        self, current: Any, xml: str,
    ) -> RecoveryEvidence | None:
        """用结构检查已读到的页面与 XML 配对一次新鲜截图，供点击复用。

        页面或截图缺失时返回 None，由 tap_chat_shortcut 回退完整读取。
        """

        page = getattr(current, "page", None)
        if not isinstance(page, PageState):
            return None
        try:
            screenshot = self.r.actions.device.screenshot(
                timeout_s=_timeout(self.r.ctx),
                parent_operation_id=self.r.ctx.operation_id,
            )
        except (DeviceError, BossActionError):
            return None
        if not isinstance(screenshot, bytes) or not screenshot:
            return None
        return RecoveryEvidence(
            page=page, ui_xml=xml, screenshot=screenshot, candidates=(),
        )

    def _read_structural_top_entry(
        self, state: UnreadGraphState, ref: ConversationRef, kind: str,
    ) -> str:
        """从当前聊天页首次读取的 XML 唯一分类入口；结构不完整时交回视觉审核。

        不再额外读取第二次 XML；结构明确可执行时用同一页 XML 配对新鲜截图并暂存，
        供紧随其后的顶部点击动作复用。原始 XML/截图只留在本进程，不进入图状态。
        """

        self.r.top_action_before = None
        try:
            current = self.r.actions.read_conversation(
                expected_ref=ref, timeout_s=_timeout(self.r.ctx))
            if current.ref != ref:
                return "unknown"
            xml = getattr(current, "ui_xml", None)
            if not isinstance(xml, str) or not xml.strip():
                return "unknown"
            labels = classify_top_entry_labels(xml)
            if not all(value != "unknown" for value in labels.values()):
                return "unknown"
            status = labels.get(kind, "unknown")
            if kind == "resume" and status == "executable" and resume_already_sent(xml):
                return "done"
            if status == "executable":
                evidence = self._structural_action_evidence(current, xml)
                if evidence is not None:
                    conversation_key = state.get("conversation_key")
                    key = conversation_key if isinstance(conversation_key, str) else None
                    self.r.top_action_before = (key, kind, evidence)
            return status
        except (BossActionError, DeviceError, ET.ParseError, records.RecordError):
            return "unknown"

    def _fresh_joint_entry(
        self, state: UnreadGraphState, kind: str, conversation_key: str,
    ) -> dict[str, Any] | None:
        """返回本入口可用的联合审核状态；无缓存、已失效或已有预留时返回 None。

        只有本次会话、缓存未被先前动作改变页面、且该入口尚无任何预留记录时，才把
        联合审核作为首次尝试的入口判定。已有 unknown/inflight/reserved/performed 时
        仍由既有去重逻辑处理，绝不再点。
        """

        cache = self.r.get_top_entries(conversation_key)
        if not isinstance(cache, dict) or cache.get("touched"):
            return None
        if kind == "resume":
            if self._latest("unread_resume", conversation_key) is not None:
                return None
        else:
            entry_type = EXCHANGE_ENTRY_TYPES[kind]
            confirm_type = EXCHANGE_CONFIRM_TYPES[kind]
            if (
                self._latest(entry_type, conversation_key) is not None
                or self._latest(confirm_type, conversation_key) is not None
            ):
                return None
        entry = (cache.get("states") or {}).get(kind)
        return entry if isinstance(entry, dict) else None

    def _apply_joint_entry(
        self, state: UnreadGraphState, ref: ConversationRef, conversation_key: str,
        kind: str, entry: dict[str, Any],
    ) -> dict[str, Any] | None:
        """按联合审核给出的入口状态执行：跳过或复用同一帧点击一次。

        可操作时用采集帧直接点击一次（点击后标记联合授权失效，后续入口重新审核）；
        已请求中/已完成时按既有合同记录跳过；缺失或无法判读时返回 None，交由调用方
        在设备串行节点重新采集该入口并单独审核，避免用可能已过期的同一帧强行判断。
        """

        action = entry.get("action")
        if action not in {"skip", "execute"}:
            return None
        # 只承认联合审核实际使用的那份证据：采集键或证据引用变了就不据此记账或
        # 点击，交由调用方在设备串行节点重新采集该入口并单独审核。
        cache = self.r.get_top_entries(conversation_key) or {}
        if (
            cache.get("capture_key") != state.get("capture_key")
            or not isinstance(cache.get("evidence_ref"), str)
        ):
            self._bump("top_entry_evidence_stale")
            return None
        frame = self._load_bound_entry_frame(cache["evidence_ref"], ref)
        if frame is None:
            self._bump("top_entry_evidence_stale")
            return None
        if action == "skip":
            self.r.mark_top_touched(conversation_key)
            if kind == "resume":
                return self._record_resume_skip(state, ref, conversation_key)
            return self._record_exchange_skip(state, ref, conversation_key, kind, None, None)
        # 点击可能改变页面：先标记联合授权失效，后续入口须重新采集与审核。
        self.r.mark_top_touched(conversation_key)
        if kind == "resume":
            return self._start_resume(state, ref, conversation_key)
        return self._start_exchange_entry(state, ref, conversation_key, kind)

    def _load_bound_entry_frame(
        self, evidence_ref: str, ref: ConversationRef,
    ) -> Any:
        """按联合审核绑定的引用取帧，并确认当前设备仍是同一目标聊天页。"""

        try:
            frame = self.r.visual.load_frame(
                evidence_ref, role="current", caption="顶部入口",
                expected_package=self.r.actions.boss_package,
            )
        except (OSError, ValueError, KeyError):
            return None
        if not self._frame_still_valid(frame, ref):
            return None
        return _recast(frame, "current", "顶部入口")

    def _latest(
        self, action_type: str, conversation_key: str
    ) -> records.GraphActionLease | None:
        """按目标会话+动作类型读取当前根 operation 的最新记录。"""

        return records.latest_root_graph_action(
            self.r.ctx.connection,
            workflow_id=UNREAD_GRAPH_WORKFLOW_ID,
            operation_id=self.r.ctx.operation_id,
            action_type=action_type,
            subject_key=conversation_key,
        )

    def _top_actions_settled(self, conversation_key: str) -> bool:
        """只读判断该会话五种顶部动作记录是否都已 performed。

        只按业务库记录判定，不读设备或模型；连接缺失或记录读取失败时返回 False，
        由调用方回退到原有联合审核/动作去重路径。
        """

        connection = getattr(self.r.ctx, "connection", None)
        if connection is None:
            return False
        try:
            states = records.latest_graph_action_states(
                connection,
                workflow_id=UNREAD_GRAPH_WORKFLOW_ID,
                subject_type="conversation",
                subject_key=conversation_key,
            )
        except records.RecordError:
            return False
        return all(
            states.get(action_type) == "performed" for action_type in TOP_ACTION_TYPES
        )

    def _reserve(
        self, action_type: str, conversation_key: str, ref: ConversationRef,
        *, subject_type: str = "conversation", subject_key: str | None = None,
    ) -> records.GraphActionLease:
        """原子预留一个具体动作步骤；活跃持有者只返回无执行权。"""

        lease = records.reserve_graph_action(
            self.r.ctx,
            workflow_id=UNREAD_GRAPH_WORKFLOW_ID,
            action_type=action_type,
            subject_type=subject_type,
            subject_key=subject_key or conversation_key,
            payload={"target": dict(target_payload(ref) or {}), "page_kind": "chat"},
        )
        return self._track_graph_action_lease(lease)

    def _record_graph(
        self, lease: records.GraphActionLease, result: str, conversation_key: str,
        evidence: dict[str, Any], *, observed: bool,
        device_operation_id: str | None = None,
        device_trace: dict[str, Any] | None = None,
    ) -> bool:
        """写入具体动作步骤结果；失败时暂停，绝不把未记录当成功继续。

        ``device_operation_id`` 与 ``device_trace`` 仅在调用方提供时写入决策 JSON 的
        顶层，缺省时不写该键，也从不写 null。失败/未完成结果在 trace 不可用时自动
        补上 ``device_trace`` 标记。
        """

        if device_trace is None and result != "performed":
            device_trace = trace_unavailable_marker(
                getattr(getattr(self.r.actions, "device", None), "trace", None)
            )
        try:
            records.record_graph_action_result(
                self.r.ctx, lease.decision_id, result,
                workflow_id=UNREAD_GRAPH_WORKFLOW_ID,
                subject_key=conversation_key,
                evidence=evidence,
                observed=observed,
                device_operation_id=device_operation_id,
                device_trace=device_trace,
            )
        except records.RecordError:
            self._set_pause("graph_action_record_failed")
            return False
        finally:
            if lease.hold is not None:
                release = getattr(lease.hold, "release", None)
                if callable(release):
                    release()
        return True

    def _ensure_unknown_followup(
        self, conversation_key: str, message_key: str, action_type: str,
        reason_code: str, evidence_ref: str | None = None,
    ) -> None:
        """把 unknown 外部动作幂等登记为 Inbox 人工核对待办。"""

        if self.r.ctx.connection is None:
            return
        try:
            records.save_unknown_action_followup(
                self.r.ctx, conversation_key=conversation_key, message_key=message_key,
                action_type=action_type, reason_code=reason_code, evidence_ref=evidence_ref,
            )
        except records.RecordError:
            self._set_pause("unknown_action_followup_record_failed")

    def _review_capture_ref(self, review_point: str, stage: str, label: str) -> str:
        """按操作、标签和当前证据序号构造稳定的审核引用。"""

        digest = hashlib.sha256(label.encode("utf-8")).hexdigest()[:16]
        return (
            f"{self.r.ctx.operation_id[:48]}:{digest}:{review_point}:{stage}:"
            f"{self.r.visual.sequence}"
        )

    def _review_payload(
        self, *, review_point: str, stage: str, label: str, result: Any,
    ) -> dict[str, Any]:
        """把视觉结果整理为可写审核记录的脱敏字段；不含聊天正文。"""

        return {
            "review_point": review_point,
            "stage": stage,
            "label": label,
            "status": result.status,
            "route": result.route,
            "reason": result.reason,
            "frames": [list(item) for item in result.frames],
            "image_bytes": result.image_bytes,
            "observed_page": (
                result.observation.observed_page if result.observation else None
            ),
            "identity": result.observation.identity if result.observation else None,
        }

    def _review_readonly(
        self,
        *,
        review_point: str,
        stage: str,
        frames: list[Any],
        target: ConversationRef | None,
        label: str,
    ) -> tuple[str, Any]:
        """只读调用视觉审核，返回审核引用与结果；不写任何业务记录。"""

        capture_ref = self._review_capture_ref(review_point, stage, label)
        result = review_stage(
            settings=self.r.settings,
            review_point=review_point,
            stage=stage,
            frames=frames,
            expected_package=self.r.actions.boss_package,
            capture_ref=capture_ref,
            target=target,
            transport=self.r.transport,
            prompt_dir=self.r.prompt_dir,
        )
        return capture_ref, result

    def _save_review(
        self, capture_ref: str, payload: dict[str, Any],
    ) -> bool:
        """串行写入一次视觉审核记录；失败返回 False 由调用方暂停。"""

        try:
            records.save_visual_review(self.r.ctx, capture_ref, payload)
        except records.RecordError:
            self._set_pause("visual_review_record_failed")
            return False
        return True

    def _review(
        self,
        *,
        review_point: str,
        stage: str,
        frames: list[Any],
        target: ConversationRef | None,
        label: str,
    ) -> Any:
        """执行视觉审核并把引用、模型判断和帧位置写入九表审核记录。"""

        capture_ref, result = self._review_readonly(
            review_point=review_point, stage=stage, frames=frames,
            target=target, label=label,
        )
        payload = self._review_payload(
            review_point=review_point, stage=stage, label=label, result=result,
        )
        if not self._save_review(capture_ref, payload):
            return type(result)("record_failed", reason="visual_review_record_failed")
        return result

    def _capture(self, state: UnreadGraphState, kind: str, role: str, caption: str) -> Any:
        """采集并保存一帧当前证据；失败返回 None 由调用方保守处理。"""

        try:
            return capture_frame(
                store=self.r.visual,
                actions=self.r.actions,
                timeout_s=_timeout(self.r.ctx),
                role=role,
                caption=caption,
                stage=f"{kind}_{role}",
                expected_package=self.r.actions.boss_package,
            )
        except (BossActionError, records.RecordError):
            return None

    def _frame_from_after_evidence(
        self, evidence: Any, kind: str, role: str, caption: str,
    ) -> CapturedFrame | None:
        """把动作层已采集的点击后证据存入证据库并构帧；证据不完整时返回 None。

        点击/确认动作返回的配对证据与工作流随后再采集的一帧等价，复用它可省去
        一次设备采集；调用方在返回 None 时回退到原来的 ``_capture`` 路径。
        """

        if (
            not isinstance(evidence, RecoveryEvidence)
            or not evidence.screenshot
            or not isinstance(evidence.ui_xml, str)
            or evidence.page is None
        ):
            return None
        try:
            return frame_from_evidence(
                store=self.r.visual, evidence=evidence, role=role,
                caption=caption, stage=f"{kind}_{role}",
                expected_package=self.r.actions.boss_package,
            )
        except Exception:  # noqa: BLE001 - 证据不可复用时由调用方回退重新采集
            return None

    def _stash_top_confirm_frame(self, conversation_key: str, frame: Any) -> None:
        """暂存最后一个顶部动作的完成帧，供最终联合确认复用同一页面证据。"""

        if isinstance(frame, CapturedFrame):
            self.r.top_confirm_frame = (conversation_key, frame)

    def _pop_top_confirm_frame(self, conversation_key: str) -> CapturedFrame | None:
        """取出并清除暂存帧；会话不一致时保留原重新采集路径。"""

        stashed = getattr(self.r, "top_confirm_frame", None)
        if isinstance(stashed, tuple) and stashed[0] == conversation_key:
            self.r.top_confirm_frame = None
            return stashed[1]
        return None

    def _filter_review_with_scan(
        self, *, frames: list[Any], stage: str, label: str,
    ) -> tuple[Any, Any]:
        """并发执行未读筛选视觉审核与随后要用的列表读取，返回（审核结果, 列表）。

        审核模型调用（网络）在后台线程发起，主线程同时读取列表（设备只读）；两者完成后
        汇合。仅主线程写审核记录与计时。审核失败或异常时返回 (None, None)，调用方据此暂停
        并丢弃已读到的列表；只有审核放行才返回列表供 scan_list 复用。全程只读、无副作用。
        """

        holder: dict[str, Any] = {}

        def run_review() -> None:
            """后台只读审核：不触库、不点设备、不写业务事实。"""

            try:
                holder["out"] = self._review_readonly(
                    review_point="unread_filter", stage=stage, frames=frames,
                    target=None, label=label,
                )
            except Exception:  # noqa: BLE001 - 工作线程异常必须收敛为可判定失败
                holder["out"] = None

        review_started = time.monotonic()
        worker = threading.Thread(
            target=run_review, name="visual-filter-review", daemon=True,
        )
        worker.start()
        scan_started = time.monotonic()
        listing: Any = None
        scan_status = "ok"
        try:
            listing = _read_message_list(
                self.r.ctx, self.r.actions, self.r.recovery, self.r.ui_recovery,
            )
        except (_UnreadWorkflowPause, BossActionError, records.RecordError):
            scan_status = "error"
            listing = None
        self.r.record_phase("scan_wait", scan_started, scan_status)
        worker.join()
        output = holder.get("out")
        if output is None:
            self.r.record_phase("filter_review", review_started, "error")
            return None, None
        capture_ref, result = output
        status = "ok" if getattr(result, "route", None) == "proceed" else "pause"
        self.r.record_phase("filter_review", review_started, status)
        payload = self._review_payload(
            review_point="unread_filter", stage=stage, label=label, result=result,
        )
        if not self._save_review(capture_ref, payload):
            return type(result)("record_failed", reason="visual_review_record_failed"), None
        return result, listing

    def review_top_entries_parallel(self, state: UnreadGraphState) -> dict[str, Any]:
        """并行扇出分支：只在纯本地复用已存采集帧时审核，否则把审核推迟给串行节点。

        本节点在工作线程中运行，严格遵守“设备动作只在串行节点”的合同：只从
        ``capture_frame_ref`` 读取已保存的截图/XML/前台事实，并用其中的页面类型、前台包、
        截图尺寸、顶部控件与聊天身份做本地校验；绝不调用 ``actions.*`` 设备读取或截图。
        采集非 ``performed``、未授权或本地复用不成立时返回 ``top_entry_parallel_deferred``
        标记并零动作跳过（不暂停、不点击），由随后的串行 ``review_top_entries`` 重新采集并
        审核。复用成立时发起一次只读模型审核并缓存结果，供串行节点按采集键复用。
        """

        if state.get("terminal") or state.get("recover_stage"):
            return {}
        deferred = {"stage": "top_entries", "top_entry_parallel_deferred": True}
        if not state.get("top_authorized"):
            return deferred
        # 五种顶部动作记录已是终态时无需任何设备或模型动作：串行预取已把该纯记录
        # 事实放入采集 scratch，这里只读取本进程句柄，不访问业务库。
        prepared = self.r.get_scratch(state.get("capture_handle"))
        prefetch = prepared.get("decision_prefetch") if isinstance(prepared, dict) else None
        if isinstance(prefetch, dict) and prefetch.get("top_actions_settled") is True:
            return {"stage": "top_entries", "top_actions_settled": True}
        if state.get("capture_result") != "performed":
            return deferred
        ref = _ref_from_state(state)
        conversation_key = state.get("conversation_key")
        if ref is None or not isinstance(conversation_key, str):
            return deferred
        frame = self._load_saved_frame_local(state, ref)
        if frame is None:
            return deferred
        labels = classify_top_entry_labels(frame.ui_xml or "")
        if all(value != "unknown" for value in labels.values()):
            states = {
                key: {"status": value, "route": "proceed" if value == "executable" else "skip",
                      "action": "execute" if value == "executable" else "skip",
                      "control_state": "enabled" if value == "executable" else value}
                for key, value in labels.items()
            }
            self.r.put_top_entries(
                conversation_key, states, capture_key=state.get("capture_key"),
                evidence_ref=frame.reference, overall_route="proceed",
            )
            return {"stage": "top_entries"}
        # 只读模型调用，不复用会写审计或请求设备恢复的串行包装。
        try:
            review = run_top_entry_review(
                settings=self.r.settings, frames=[frame],
                expected_package=self.r.actions.boss_package,
                capture_ref=self._review_capture_ref(
                    "unread_top_entries", "entry_check", f"top_entries:{conversation_key}"),
                target=ref, transport=self.r.transport, prompt_dir=self.r.prompt_dir,
            )
            if review.result.status == "input_invalid" or review.result.route != "proceed" or not review.entries:
                return deferred
            states = {entry.control_key: {
                "status": entry.status, "route": entry.route, "action": entry.action,
                "control_state": entry.control_state,
            } for entry in review.entries}
            self.r.put_top_entries(
                conversation_key, states, capture_key=state.get("capture_key"),
                evidence_ref=frame.reference, overall_route=review.result.route,
            )
        except Exception:
            return deferred
        return {"stage": "top_entries"}

    @_timed("top_entries")
    def review_top_entries(self, state: UnreadGraphState) -> dict[str, Any]:
        """串行节点：一次联合审核顶部三入口，复用采集聊天帧并缓存三入口状态。

        仅当三入口任一已授权时执行，避免无授权的多余模型调用。本节点在主线程运行，允许
        设备动作：优先复用 ``capture_frame_ref`` 指向的同一聊天帧（并对当前设备复核），
        页面或身份不一致时重新采集一帧。只发一次 ``unread_top_entries/entry_check`` 请求，
        不点击、不写库；审核失败、schema 不符或身份不符时三入口全部未知并保持现场。
        """

        if state.get("terminal") or state.get("recover_stage"):
            return {}
        if not state.get("top_authorized"):
            return {"stage": "top_entries", "top_entry_result": None}
        ref = _ref_from_state(state)
        conversation_key = state.get("conversation_key")
        if ref is None or not isinstance(conversation_key, str):
            return {"stage": "top_entries", **_pause(
                state, "conversation_identity_unavailable", "chat")}
        if self._top_actions_settled(conversation_key):
            # 五种顶部动作记录都已完成：不读帧、不调模型、不写缓存，直接进入回复。
            # 记录事实来自业务库；后续回复节点没有 top_entry_result 消费者。
            return {
                "stage": "top_entries", "top_actions_settled": True,
                "top_entry_result": {
                    "evidence_ref": None, "page": state.get("page_kind"),
                    "entries": {
                        "resume": "requested", "wechat": "requested",
                        "phone": "requested",
                    },
                    "source": "records",
                },
            }
        cached = self.r.get_top_entries(conversation_key)
        if isinstance(cached, dict):
            if cached.get("capture_key") == state.get("capture_key"):
                # 本会话已联合审核且依据仍是当前采集：不重复发起模型请求。
                return {"stage": "top_entries"}
            # 采集键已变（回复重采/恢复）：旧证据与旧授权一并失效，按新帧重审。
            self.r.drop_top_entries(conversation_key)
        frame = self._reuse_or_capture_chat_frame(state)
        if frame is None:
            return {"stage": "top_entries", **_pause(
                state, "visual_frame_unavailable", "chat")}
        labels = classify_top_entry_labels(frame.ui_xml or "")
        if all(value != "unknown" for value in labels.values()):
            states = {
                key: {"status": value, "route": "proceed" if value == "executable" else "skip",
                      "action": "execute" if value == "executable" else "skip",
                      "control_state": "enabled" if value == "executable" else value}
                for key, value in labels.items()
            }
            self.r.put_top_entries(
                conversation_key, states, capture_key=state.get("capture_key"),
                evidence_ref=frame.reference, overall_route="proceed",
            )
            return {"stage": "top_entries", "top_entry_result": {
                "evidence_ref": frame.reference, "page": frame.page.kind.value,
                "entries": {key: value["status"] for key, value in states.items()},
                "source": "xml",
            }}
        return self._run_top_entry_review(state, frame, ref, conversation_key)

    def _run_top_entry_review(
        self, state: UnreadGraphState, frame: Any,
        ref: ConversationRef, conversation_key: str,
        *, model: str | None = None,
    ) -> dict[str, Any]:
        """用给定帧发起一次顶部联合审核（只读模型，无设备动作）并缓存结果。"""

        capture_ref = self._review_capture_ref(
            "unread_top_entries", "entry_check", f"top_entries:{conversation_key}")
        try:
            review = run_top_entry_review(
                settings=self.r.settings,
                frames=[frame],
                expected_package=self.r.actions.boss_package,
                capture_ref=capture_ref,
                target=ref,
                transport=self.r.transport,
                prompt_dir=self.r.prompt_dir,
                model=model,
            )
        except Exception:
            return {"stage": "top_entries", **_pause(
                state, "top_entries_visual_unavailable", "chat")}
        if review.result.status == "input_invalid":
            return {"stage": "top_entries", **_pause(
                state, "top_entries_visual_invalid", "chat")}
        if review.result.route == "recover":
            return self._request_recovery(
                state, "review_top_entries", "chat", "visual_blocking_dialog")
        if not review.entries:
            return {"stage": "top_entries", **_pause(
                state, "top_entries_not_confirmed", "chat")}
        states = {
            entry.control_key: {
                "status": entry.status, "route": entry.route, "action": entry.action,
                "control_state": entry.control_state,
            }
            for entry in review.entries
        }
        # 绑定本次联合审核实际使用的帧与采集键：点击时只认这一份证据，不事后回读
        # state 里的旧引用，避免审核期间换会话或重采后仍用旧帧放行。
        self.r.put_top_entries(
            conversation_key, states,
            capture_key=state.get("capture_key"), evidence_ref=frame.reference,
            overall_route=review.result.route,
        )
        return {
            "stage": "top_entries",
            "top_entry_result": {
                "evidence_ref": frame.reference,
                "page": frame.page.kind.value,
                "entries": {
                    key: value["status"] for key, value in states.items()
                },
            },
        }

    @_timed("top_entries_confirm")
    def confirm_top_entries(self, state: UnreadGraphState) -> dict[str, Any]:
        """在三个顶部动作结束后联合确认一次；失败最多重审一次，不重放动作。"""

        ref = _ref_from_state(state)
        conversation_key = state.get("conversation_key")
        if ref is None or not isinstance(conversation_key, str):
            return {"stage": "top_entries_confirm", **_pause(
                state, "conversation_identity_unavailable", "chat")}
        frame = self._pop_top_confirm_frame(conversation_key) or self._capture(
            state, "top_entries_confirm", "current", "顶部入口最终状态",
        )
        if frame is None:
            return {"stage": "top_entries_confirm", "skip_conversation": True,
                    "preserve_pending": True, "pending_finish_result": "needs_review",
                    "reason": "top_entry_confirm_unavailable"}
        if self._structural_top_confirmed(state, frame):
            return {"stage": "top_entries_confirm", "top_entry_confirmed": True}
        review = None
        for attempt in range(2):
            try:
                review = run_top_entry_review(
                    settings=self.r.settings, frames=[frame],
                    expected_package=self.r.actions.boss_package,
                    capture_ref=self._review_capture_ref(
                        "unread_top_entries", "entry_check",
                        f"top_entries_final:{conversation_key}:{attempt}"),
                    target=ref, transport=self.r.transport,
                    prompt_dir=self.r.prompt_dir,
                    model=None,
                )
            except Exception:
                review = None
            if review is not None and len(review.entries) == 3 and all(
                    entry.action == "skip" for entry in review.entries):
                return {"stage": "top_entries_confirm", "top_entry_confirmed": True}
        # 最终确认失败保留待核对状态并结束本会话动作，返回列表继续扫描；不重放入口。
        self._bump("top_entry_unconfirmed")
        return {"stage": "top_entries_confirm", "top_entry_confirmed": False,
                "top_entry_unconfirmed": True, "skip_conversation": True,
                "preserve_pending": True, "pending_finish_result": "needs_review"}

    def _structural_top_confirmed(self, state: UnreadGraphState, frame: Any) -> bool:
        """以 XML 标签和已执行记录确认三个入口，避免视觉模型被简历旧标签误导。

        微信/电话必须是请求中或已完成；简历标签在已发送后仍显示「发简历」，因此
        只要本次简历记录为 performed/already_done，就允许其保持可操作标签。
        """

        xml = getattr(frame, "ui_xml", None)
        if not isinstance(xml, str) or not xml:
            return False
        labels = classify_top_entry_labels(xml)
        for kind, status in labels.items():
            if status in {"requested", "done"}:
                continue
            if (kind == "resume" and status == "executable"
                    and state.get("resume_state") in {"performed", "already_done"}):
                continue
            return False
        return True

    def _load_saved_frame_local(
        self, state: UnreadGraphState, ref: ConversationRef,
    ) -> Any:
        """只从已存证据加载并本地校验采集聊天帧；不可用时返回 None。

        全部判定源自磁盘上的截图、XML 与前台事实，不触发任何 ``actions.*`` 设备动作；
        无法本地复用即由调用方退回串行节点重新采集。
        """

        frame_ref = state.get("capture_frame_ref")
        if not isinstance(frame_ref, str):
            return None
        try:
            frame = self.r.visual.load_frame(
                frame_ref, role="current", caption="顶部入口联合审核",
                expected_package=self.r.actions.boss_package,
            )
        except (OSError, ValueError, KeyError):
            return None
        if frame is None or not self._saved_frame_reusable(frame, ref):
            return None
        return _recast(frame, "current", "顶部入口联合审核")

    def _saved_frame_reusable(self, frame: Any, ref: ConversationRef) -> bool:
        """仅凭已存证据判定帧可复用：页面、前台包、尺寸、顶部控件与身份全部一致。

        不读取当前设备，因此可在并行工作线程调用；任一证据缺失或聊天头身份与目标不符
        即返回 False，交由串行节点按当前设备重新采集。
        """

        page = getattr(frame, "page", None)
        if page is None or page.kind != PageKind.CHAT:
            return False
        facts = getattr(getattr(frame, "input", None), "foreground", None)
        if facts is None or not getattr(facts, "capture_verified", False):
            return False
        if getattr(facts, "package", None) != self.r.actions.boss_package:
            return False
        if getattr(frame, "dimensions", None) is None:
            return False
        xml = getattr(frame, "ui_xml", None)
        if not xml:
            return False
        try:
            if not _toolbar_signature(xml):
                return False
            # 校验器只解析 XML；失败构造错误时仅提供本地 trace 占位，隔离真实设备。
            _verify_chat_identity(
                SimpleNamespace(device=SimpleNamespace(trace=SimpleNamespace(trace_id=None))),
                xml, ref, page, self.r.ctx.operation_id,
            )
        except (BossActionError, ET.ParseError):
            return False
        return True

    def _reuse_or_capture_chat_frame(self, state: UnreadGraphState) -> Any:
        """优先复用采集时保存的聊天帧；证据失效或页面变化时在串行节点重采一帧。

        复用条件不只看硬盘旧证据：帧文件可读、保存的前台页仍是聊天页、保存的 XML
        仍含顶部入口控件、且当前设备前台仍是 BOSS 聊天页、当前聊天身份仍等于目标、
        当前屏幕尺寸与截图一致。任一条件不成立即重新采集，避免审核期间切到别的会话
        或遮挡后仍用旧帧放行。
        """

        frame_ref = state.get("capture_frame_ref")
        ref = _ref_from_state(state)
        if isinstance(frame_ref, str) and ref is not None:
            try:
                frame = self.r.visual.load_frame(
                    frame_ref, role="current", caption="顶部入口联合审核",
                    expected_package=self.r.actions.boss_package,
                )
            except (OSError, ValueError, KeyError):
                frame = None
            if frame is not None and self._frame_still_valid(frame, ref):
                return _recast(frame, "current", "顶部入口联合审核")
        return self._capture(state, "top_entries", "current", "顶部入口联合审核")

    def _frame_still_valid(self, frame: Any, ref: ConversationRef) -> bool:
        """串行核对已存帧与当前设备：页面、控件、身份与尺寸全部一致才算可复用。"""

        if frame.page.kind != PageKind.CHAT or not frame.input.foreground.capture_verified:
            return False
        xml = frame.ui_xml or ""
        if frame.dimensions is None:
            return False
        try:
            page = self.r.actions.inspect_page(timeout_s=_timeout(self.r.ctx))
            if (
                page.kind != PageKind.CHAT
                or page.package != self.r.actions.boss_package
                or page.activity != frame.page.activity
            ):
                return False
            size = self.r.actions.device.get_screen_size(
                timeout_s=_timeout(self.r.ctx),
            )
            if not _same_frame_size(frame.dimensions, size):
                return False
            view = self.r.actions.read_conversation(
                expected_ref=ref, timeout_s=_timeout(self.r.ctx),
            )
            if view.ref != ref:
                return False
            saved = _toolbar_signature(xml)
            current = self.r.actions.device.dump_ui(timeout_s=_timeout(self.r.ctx))
            return bool(saved) and saved == _toolbar_signature(current)
        except (BossActionError, DeviceError, ET.ParseError, records.RecordError):
            # 身份不符或页面已换：不再复用旧帧；由重新采集或既有合同保守处理。
            return False

    def _run_resume(
        self, state: UnreadGraphState, ref: ConversationRef, conversation_key: str,
    ) -> dict[str, Any]:
        """简历入口按会话去重；入口可操作才点击，只有对勾证据才算完成。"""

        existing = self._latest("unread_resume", conversation_key)
        if existing is not None and existing.state == "performed":
            self.r.counts["resume_performed"] += 1
            return {"stage": "resume_action", "resume_state": "performed"}
        if existing is not None and existing.state == "not_performed":
            self.r.counts["resume_not_performed"] += 1
            self._mark_partial("resume_not_performed")
            return {"stage": "resume_action", "resume_state": "not_performed"}
        entry = self._capture(state, "resume", "current", "发简历入口")
        if entry is None:
            return {"stage": "resume_action", **_pause(state, "visual_frame_unavailable", "chat")}
        review = self._review(
            review_point="unread_resume", stage="existing_check", frames=[entry],
            target=ref, label=f"resume:{conversation_key}",
        )
        if review.status == "input_invalid" or review.reason == "visual_review_record_failed":
            return {"stage": "resume_action", **_pause(state, "visual_review_unavailable", "chat")}
        if existing is not None and (existing.state == "unknown" or existing.inflight):
            return self._observe_resume(state, existing, entry, review, conversation_key)
        if review.action == "skip":
            return self._record_resume_skip(state, ref, conversation_key)
        if review.action != "execute":
            return {"stage": "resume_action", **_pause(state, "resume_undetermined", "chat")}
        return self._start_resume(state, ref, conversation_key)

    def _start_resume(
        self, state: UnreadGraphState, ref: ConversationRef, conversation_key: str,
    ) -> dict[str, Any]:
        """入口可操作时预留并发起点一次；点击前写 inflight。"""

        try:
            lease = self._reserve("unread_resume", conversation_key, ref)
        except records.RecordError as error:
            return {"stage": "resume_action", **_pause(state, error.reason, "chat")}
        if lease.state in {"performed", "not_performed"}:
            self.r.counts[f"resume_{lease.state}"] += 1
            return {"stage": "resume_action", "resume_state": lease.state}
        if lease.hold is None and lease.state == "reserved":
            return {"stage": "resume_action", **_pause(state, "reservation_active", "chat")}
        return self._execute_resume(state, lease, conversation_key)

    def _execute_resume(
        self, state: UnreadGraphState, lease: records.GraphActionLease,
        conversation_key: str,
    ) -> dict[str, Any]:
        """点击发简历一次并审核对勾；只有实际完成证据才记录 performed。"""

        try:
            records.mark_graph_action_inflight(
                self.r.ctx, lease.decision_id,
                workflow_id=UNREAD_GRAPH_WORKFLOW_ID,
                subject_key=conversation_key, stage="resume_tap",
            )
        except records.RecordError as error:
            return {"stage": "resume_action", **_pause(state, error.reason, "chat")}
        before_evidence = self._take_top_action_before(conversation_key, "resume")
        try:
            tapped = self.r.actions.tap_chat_shortcut(
                "resume", timeout_s=_timeout(self.r.ctx),
                **({"before": before_evidence} if before_evidence is not None else {}),
            )
        except BossActionError as error:
            result = "unknown" if error.effect_may_have_occurred else "not_performed"
            if not self._record_graph(lease, result, conversation_key, {"action": "resume", "stage": "tap"}, observed=False, device_operation_id=error.device_operation_id, device_trace=trace_unavailable_marker(error)):
                return {"stage": "resume_action", **_pause(state, "graph_action_record_failed", "chat")}
            if result == "unknown":
                message_key = state.get("target_message_key")
                if isinstance(message_key, str):
                    self._ensure_unknown_followup(
                        conversation_key, message_key, "unread_resume", "unknown_action",
                        self.r.ui_recovery.last_evidence_ref,
                    )
                return {"stage": "resume_action", "resume_state": "unknown", "skip_conversation": True, "pending_finish_result": "unknown"}
            self._mark_partial("resume_not_performed")
            return {"stage": "resume_action", "resume_state": "not_performed"}
        if tapped.clicks != 1:
            if not self._record_graph(lease, "not_performed", conversation_key, {"action": "resume", "stage": "tap"}, observed=False):
                return {"stage": "resume_action", **_pause(state, "graph_action_record_failed", "chat")}
            self._mark_partial("resume_not_performed")
            return {"stage": "resume_action", "resume_state": "not_performed"}
        after = (
            self._frame_from_after_evidence(
                getattr(tapped, "after", None), "resume", "after", "发简历点击后",
            )
            or self._capture(state, "resume", "after", "发简历点击后")
        )
        if after is not None and after.page.kind == PageKind.DIALOG:
            try:
                confirmed = self.r.actions.confirm_chat_shortcut(
                    "resume", timeout_s=_timeout(self.r.ctx),
                    **({"before": tapped.after} if getattr(tapped, "after", None) is not None else {}),
                )
            except BossActionError as error:
                return {"stage": "resume_action", **_pause(state, error.reason, "dialog")}
            if confirmed.clicks != 1:
                return {"stage": "resume_action", **_pause(state, confirmed.status, "dialog")}
            after = (
                self._frame_from_after_evidence(
                    getattr(confirmed, "after", None), "resume", "after", "确认发送附件简历后",
                )
                or self._capture(state, "resume", "after", "确认发送附件简历后")
            )
        if after is None:
            if not self._record_graph(lease, "unknown", conversation_key, {"action": "resume", "stage": "after"}, observed=False):
                return {"stage": "resume_action", **_pause(state, "graph_action_record_failed", "chat")}
            message_key = state.get("target_message_key")
            if isinstance(message_key, str):
                self._ensure_unknown_followup(
                    conversation_key, message_key, "unread_resume", "unknown_action",
                    self.r.ui_recovery.last_evidence_ref,
                )
            return {"stage": "resume_action", "resume_state": "unknown", "skip_conversation": True, "pending_finish_result": "unknown"}
        status = classify_top_entry_labels(after.ui_xml or "").get("resume", "unknown")
        result = "performed" if (
            status in {"requested", "done"}
            or resume_already_sent(after.ui_xml or "")
        ) else "unknown"
        visual_after = None
        if result != "performed" and after.page.kind == PageKind.CHAT:
            # 部分版本发送成功后文字仍是“发简历”，只有入口图标出现青绿对勾；
            # XML 不暴露角标，此时用一次只读视觉审核（after_click）确认。
            ref = _ref_from_state(state)
            before_frame = self._frame_from_after_evidence(
                getattr(tapped, "before", None), "resume", "before", "发简历点击前",
            )
            if ref is not None and before_frame is not None:
                try:
                    review = self._review(
                        review_point="unread_resume", stage="after_click",
                        frames=[before_frame, after], target=ref,
                        label=f"resume_after:{conversation_key}",
                    )
                except Exception:  # noqa: BLE001 - 视觉不可用时保留原 unknown 结论
                    review = None
                if _resume_after_confirmed(review):
                    result = "performed"
                    visual_after = review.observation.observed_page
        evidence = {
            "action": "resume", "stage": "after", "status": status,
            "observed_page": after.page.kind.value,
        }
        if visual_after is not None:
            evidence["visual_after"] = visual_after
        if not self._record_graph(
            lease, result, conversation_key, evidence, observed=False,
        ):
            return {"stage": "resume_action", **_pause(state, "graph_action_record_failed", "chat")}
        self.r.counts[f"resume_{result}"] += 1
        if result != "performed":
            message_key = state.get("target_message_key")
            if isinstance(message_key, str):
                self._ensure_unknown_followup(
                    conversation_key, message_key, "unread_resume", "unknown_action",
                    self.r.ui_recovery.last_evidence_ref,
                )
            return {"stage": "resume_action", "resume_state": "unknown", "skip_conversation": True, "pending_finish_result": "unknown"}
        self._stash_top_confirm_frame(conversation_key, after)
        return {"stage": "resume_action", "resume_state": "performed"}

    def _observe_resume(
        self, state: UnreadGraphState, lease: records.GraphActionLease,
        entry: Any, review: Any, conversation_key: str,
    ) -> dict[str, Any]:
        """旧预留只读复核：已出现对勾记为完成；仍可操作且未点过才可执行。"""

        if review.action == "skip":
            if not self._record_graph(lease, "performed", conversation_key, {"action": "resume", "stage": "reconcile"}, observed=True):
                return {"stage": "resume_action", **_pause(state, "graph_action_record_failed", "chat")}
            self.r.counts["resume_reconciled"] += 1
            return {"stage": "resume_action", "resume_state": "performed"}
        if review.action == "execute" and lease.state == "reserved" and not lease.inflight:
            # 预留已写但从未点击，且当前入口仍可操作：重新判定后执行一次。
            ref = _ref_from_state(state)
            if ref is None:
                return {"stage": "resume_action", **_pause(state, "conversation_identity_unavailable", "chat")}
            try:
                fresh = self._reserve("unread_resume", conversation_key, ref)
            except records.RecordError as error:
                return {"stage": "resume_action", **_pause(state, error.reason, "chat")}
            if fresh.hold is None and fresh.state == "reserved":
                return {"stage": "resume_action", **_pause(state, "reservation_active", "chat")}
            return self._execute_resume(state, fresh, conversation_key)
        return {"stage": "resume_action", "resume_state": "unknown", "skip_conversation": True, "pending_finish_result": "unknown"}

    def _record_resume_skip(
        self, state: UnreadGraphState, ref: ConversationRef, conversation_key: str,
    ) -> dict[str, Any]:
        """入口已显示对勾：记录完成，不点击。"""

        try:
            lease = self._reserve("unread_resume", conversation_key, ref)
        except records.RecordError as error:
            return {"stage": "resume_action", **_pause(state, error.reason, "chat")}
        if lease.hold is None and lease.state == "reserved":
            return {"stage": "resume_action", **_pause(state, "reservation_active", "chat")}
        if lease.state not in {"performed", "not_performed"}:
            if not self._record_graph(lease, "performed", conversation_key, {"action": "resume", "stage": "entry", "skipped": True}, observed=True):
                return {"stage": "resume_action", **_pause(state, "graph_action_record_failed", "chat")}
        if lease.hold is not None:
            lease.hold.release()
        return {"stage": "resume_action", "resume_state": "already_done"}

    def _run_exchange(
        self, state: UnreadGraphState, ref: ConversationRef,
        conversation_key: str, kind: str,
    ) -> dict[str, Any]:
        """入口与确认分别预留；确认后只认返回聊天的请求中时钟。"""

        entry_type = EXCHANGE_ENTRY_TYPES[kind]
        confirm_type = EXCHANGE_CONFIRM_TYPES[kind]
        entry = self._latest(entry_type, conversation_key)
        confirm = self._latest(confirm_type, conversation_key)
        if confirm is not None and confirm.state == "performed":
            self.r.counts[f"{kind}_performed"] += 1
            return {"stage": f"{kind}_action", f"{kind}_state": "performed"}
        if entry is not None and entry.state == "not_performed":
            self.r.counts[f"{kind}_not_performed"] += 1
            self._mark_partial(f"{kind}_not_performed")
            return {"stage": f"{kind}_action", f"{kind}_state": "not_performed"}

        frame = self._capture(state, kind, "current", f"{kind} 入口")
        if frame is None:
            return {"stage": f"{kind}_action", **_pause(state, "visual_frame_unavailable", "chat")}
        if frame.page.kind == PageKind.DIALOG:
            return self._observe_exchange_dialog(state, ref, conversation_key, kind, entry, confirm, frame)
        review = self._review(
            review_point=_TOP_REVIEW_POINTS[kind], stage="entry_check", frames=[frame],
            target=ref, label=f"{kind}_entry:{conversation_key}",
        )
        if review.status == "input_invalid" or review.reason == "visual_review_record_failed":
            return {"stage": f"{kind}_action", **_pause(state, "visual_review_unavailable", "chat")}
        if review.action == "skip":
            return self._record_exchange_skip(state, ref, conversation_key, kind, entry, confirm)
        if entry is not None and (entry.state == "unknown" or entry.inflight):
            return self._observe_exchange(state, ref, conversation_key, kind, entry, review)
        if entry is not None and entry.state == "performed":
            # 入口已点过，但当前聊天仍可操作：可能确认被打断或入口无效果，不重放。
            return {"stage": f"{kind}_action", f"{kind}_state": "unknown", "skip_conversation": True, "pending_finish_result": "unknown"}
        if review.action != "execute":
            return {"stage": f"{kind}_action", **_pause(state, f"{kind}_undetermined", "chat")}
        return self._start_exchange_entry(state, ref, conversation_key, kind)

    def _start_exchange_entry(
        self, state: UnreadGraphState, ref: ConversationRef,
        conversation_key: str, kind: str,
    ) -> dict[str, Any]:
        """预留入口并点击一次；点击前写 inflight。"""

        try:
            lease = self._reserve(EXCHANGE_ENTRY_TYPES[kind], conversation_key, ref)
        except records.RecordError as error:
            return {"stage": f"{kind}_action", **_pause(state, error.reason, "chat")}
        if lease.state in {"performed", "not_performed"}:
            self.r.counts[f"{kind}_entry_{lease.state}"] += 1
            return {"stage": f"{kind}_action", f"{kind}_state": lease.state}
        if lease.hold is None and lease.state == "reserved":
            return {"stage": f"{kind}_action", **_pause(state, "reservation_active", "chat")}
        return self._execute_exchange_entry(state, lease, conversation_key, kind)

    def _execute_exchange_entry(
        self, state: UnreadGraphState, lease: records.GraphActionLease,
        conversation_key: str, kind: str,
    ) -> dict[str, Any]:
        """点击交换入口一次并读取点击后的页面。"""

        try:
            records.mark_graph_action_inflight(
                self.r.ctx, lease.decision_id,
                workflow_id=UNREAD_GRAPH_WORKFLOW_ID,
                subject_key=conversation_key, stage=f"{kind}_entry_tap",
            )
        except records.RecordError as error:
            return {"stage": f"{kind}_action", **_pause(state, error.reason, "chat")}
        before_evidence = self._take_top_action_before(conversation_key, kind)
        try:
            tapped = self.r.actions.tap_chat_shortcut(
                kind, timeout_s=_timeout(self.r.ctx),
                **({"before": before_evidence} if before_evidence is not None else {}),
            )
        except BossActionError as error:
            result = "unknown" if error.effect_may_have_occurred else "not_performed"
            if not self._record_graph(lease, result, conversation_key, {"action": kind, "step": "entry"}, observed=False, device_operation_id=error.device_operation_id, device_trace=trace_unavailable_marker(error)):
                return {"stage": f"{kind}_action", **_pause(state, "graph_action_record_failed", "chat")}
            if result == "unknown":
                message_key = state.get("target_message_key")
                if isinstance(message_key, str):
                    self._ensure_unknown_followup(
                        conversation_key, message_key, EXCHANGE_ENTRY_TYPES[kind], "unknown_action",
                        self.r.ui_recovery.last_evidence_ref,
                    )
                return {"stage": f"{kind}_action", f"{kind}_state": "unknown", "skip_conversation": True, "pending_finish_result": "unknown"}
            self._mark_partial(f"{kind}_not_performed")
            return {"stage": f"{kind}_action", f"{kind}_state": "not_performed"}
        if tapped.clicks != 1:
            if not self._record_graph(lease, "not_performed", conversation_key, {"action": kind, "step": "entry"}, observed=False):
                return {"stage": f"{kind}_action", **_pause(state, "graph_action_record_failed", "chat")}
            self._mark_partial(f"{kind}_not_performed")
            return {"stage": f"{kind}_action", f"{kind}_state": "not_performed"}
        taps = 1
        action_frame = (
            self._frame_from_after_evidence(
                getattr(tapped, "after", None), kind, "action", f"{kind} 点击后",
            )
            or self._capture(state, kind, "action", f"{kind} 点击后")
        )
        if action_frame is None:
            if not self._record_graph(lease, "unknown", conversation_key, {"action": kind, "step": "entry", "taps": taps}, observed=False):
                return {"stage": f"{kind}_action", **_pause(state, "graph_action_record_failed", "chat")}
            message_key = state.get("target_message_key")
            if isinstance(message_key, str):
                self._ensure_unknown_followup(
                    conversation_key, message_key, EXCHANGE_ENTRY_TYPES[kind],
                    "unknown_action", self.r.ui_recovery.last_evidence_ref,
                )
            return {"stage": f"{kind}_action", f"{kind}_state": "unknown", "skip_conversation": True, "pending_finish_result": "unknown"}
        status = classify_top_entry_labels(action_frame.ui_xml or "").get(kind, "unknown")
        if action_frame.page.kind != PageKind.DIALOG and status == "executable":
            # 入口仍显示可操作表示这次点击没有生效；无副作用证据下最多补点一次。
            try:
                tapped = self.r.actions.tap_chat_shortcut(kind, timeout_s=_timeout(self.r.ctx))
            except BossActionError as error:
                result = "unknown" if error.effect_may_have_occurred else "not_performed"
                if not self._record_graph(lease, result, conversation_key, {"action": kind, "step": "entry", "taps": taps}, observed=False, device_operation_id=error.device_operation_id, device_trace=trace_unavailable_marker(error)):
                    return {"stage": f"{kind}_action", **_pause(state, "graph_action_record_failed", "chat")}
                if result == "unknown":
                    message_key = state.get("target_message_key")
                    if isinstance(message_key, str):
                        self._ensure_unknown_followup(
                            conversation_key, message_key, EXCHANGE_ENTRY_TYPES[kind], "unknown_action",
                            self.r.ui_recovery.last_evidence_ref,
                        )
                    return {"stage": f"{kind}_action", f"{kind}_state": "unknown", "skip_conversation": True, "pending_finish_result": "unknown"}
                self._mark_partial(f"{kind}_not_performed")
                return {"stage": f"{kind}_action", f"{kind}_state": "not_performed"}
            if tapped.clicks != 1:
                if not self._record_graph(lease, "not_performed", conversation_key, {"action": kind, "step": "entry", "taps": taps}, observed=False):
                    return {"stage": f"{kind}_action", **_pause(state, "graph_action_record_failed", "chat")}
                self._mark_partial(f"{kind}_not_performed")
                return {"stage": f"{kind}_action", f"{kind}_state": "not_performed"}
            taps += 1
            action_frame = (
                self._frame_from_after_evidence(
                    getattr(tapped, "after", None), kind, "action", f"{kind} 补点后",
                )
                or self._capture(state, kind, "action", f"{kind} 补点后")
            )
            if action_frame is None:
                if not self._record_graph(lease, "unknown", conversation_key, {"action": kind, "step": "entry", "taps": taps}, observed=False):
                    return {"stage": f"{kind}_action", **_pause(state, "graph_action_record_failed", "chat")}
                message_key = state.get("target_message_key")
                if isinstance(message_key, str):
                    self._ensure_unknown_followup(
                        conversation_key, message_key, EXCHANGE_ENTRY_TYPES[kind],
                        "unknown_action", self.r.ui_recovery.last_evidence_ref,
                    )
                return {"stage": f"{kind}_action", f"{kind}_state": "unknown", "skip_conversation": True, "pending_finish_result": "unknown"}
        if action_frame.page.kind == PageKind.DIALOG:
            if not self._record_graph(lease, "performed", conversation_key, {"action": kind, "step": "entry", "taps": taps, "observed": "dialog"}, observed=True):
                return {"stage": f"{kind}_action", **_pause(state, "graph_action_record_failed", "chat")}
            return self._confirm_exchange(
                state, conversation_key, kind, lease, None, action_frame,
                before_evidence=getattr(tapped, "after", None),
            )
        # 没有真实弹窗：可能已直接请求；只接受请求中时钟。
        return self._judge_exchange_return(
            state, conversation_key, kind, action_frame,
            confirm_lease=None, entry_lease=lease, entry_taps=taps,
        )

    def _observe_exchange_dialog(
        self, state: UnreadGraphState, ref: ConversationRef, conversation_key: str,
        kind: str, entry: records.GraphActionLease | None,
        confirm: records.GraphActionLease | None, frame: Any,
    ) -> dict[str, Any]:
        """当前已是真实弹窗：入口已点或从未点过，按状态决定确认或暂停。"""

        if entry is None or (entry.state == "reserved" and not entry.inflight):
            # 从未点击入口却出现真实弹窗，不能把它当作本动作的确认框。
            return {"stage": f"{kind}_action", **_pause(state, f"{kind}_dialog_unexpected", "chat")}
        if entry.state in {"reserved", "unknown"}:
            if not self._record_graph(entry, "performed", conversation_key, {"action": kind, "step": "entry", "observed": "dialog"}, observed=True):
                return {"stage": f"{kind}_action", **_pause(state, "graph_action_record_failed", "chat")}
        return self._confirm_exchange(
            state, conversation_key, kind, None, confirm,
            _recast(frame, "action", f"{kind} 确认框"),
        )

    def _confirm_exchange(
        self, state: UnreadGraphState, conversation_key: str, kind: str,
        entry_lease: records.GraphActionLease | None,
        confirm_lease: records.GraphActionLease | None, action_frame: Any,
        *, before_evidence: Any = None,
    ) -> dict[str, Any]:
        """确认真实弹窗一次；确认与入口使用各自预留和 inflight。"""

        ref = _ref_from_state(state)
        if ref is None:
            return {"stage": f"{kind}_action", **_pause(state, "conversation_identity_unavailable", "chat")}
        try:
            lease = confirm_lease or self._reserve(EXCHANGE_CONFIRM_TYPES[kind], conversation_key, ref)
        except records.RecordError as error:
            return {"stage": f"{kind}_action", **_pause(state, error.reason, "chat")}
        if lease.state == "performed":
            self.r.counts[f"{kind}_performed"] += 1
            return {"stage": f"{kind}_action", f"{kind}_state": "performed"}
        if lease.state == "not_performed":
            self.r.counts[f"{kind}_not_performed"] += 1
            self._mark_partial(f"{kind}_not_performed")
            return {"stage": f"{kind}_action", f"{kind}_state": "not_performed"}
        if lease.inflight:
            return self._observe_exchange_confirm(state, lease, conversation_key, kind)
        if lease.hold is None and lease.state == "reserved":
            return {"stage": f"{kind}_action", **_pause(state, "reservation_active", "chat")}
        try:
            records.mark_graph_action_inflight(
                self.r.ctx, lease.decision_id,
                workflow_id=UNREAD_GRAPH_WORKFLOW_ID,
                subject_key=conversation_key, stage=f"{kind}_confirm_tap",
            )
        except records.RecordError as error:
            return {"stage": f"{kind}_action", **_pause(state, error.reason, "chat")}
        try:
            confirmed = self.r.actions.confirm_chat_shortcut(
                kind, timeout_s=_timeout(self.r.ctx),
                **({"before": before_evidence} if before_evidence is not None else {}),
            )
        except BossActionError as error:
            result = "unknown" if error.effect_may_have_occurred else "not_performed"
            if not self._record_graph(lease, result, conversation_key, {"action": kind, "step": "confirm"}, observed=False, device_operation_id=error.device_operation_id, device_trace=trace_unavailable_marker(error)):
                return {"stage": f"{kind}_action", **_pause(state, "graph_action_record_failed", "chat")}
            if result == "unknown":
                message_key = state.get("target_message_key")
                if isinstance(message_key, str):
                    self._ensure_unknown_followup(
                        conversation_key, message_key, EXCHANGE_CONFIRM_TYPES[kind], "unknown_action",
                        self.r.ui_recovery.last_evidence_ref,
                    )
                return {"stage": f"{kind}_action", f"{kind}_state": "unknown", "skip_conversation": True, "pending_finish_result": "unknown"}
            self._mark_partial(f"{kind}_not_performed")
            return {"stage": f"{kind}_action", f"{kind}_state": "not_performed"}
        if confirmed.clicks != 1:
            if not self._record_graph(lease, "not_performed", conversation_key, {"action": kind, "step": "confirm"}, observed=False):
                return {"stage": f"{kind}_action", **_pause(state, "graph_action_record_failed", "chat")}
            self._mark_partial(f"{kind}_not_performed")
            return {"stage": f"{kind}_action", f"{kind}_state": "not_performed"}
        after = (
            self._frame_from_after_evidence(
                getattr(confirmed, "after", None), kind, "after", f"{kind} 确认后",
            )
            or self._capture(state, kind, "after", f"{kind} 确认后")
        )
        if after is None:
            if not self._record_graph(lease, "unknown", conversation_key, {"action": kind, "step": "confirm"}, observed=False):
                return {"stage": f"{kind}_action", **_pause(state, "graph_action_record_failed", "chat")}
            message_key = state.get("target_message_key")
            if isinstance(message_key, str):
                self._ensure_unknown_followup(
                    conversation_key, message_key, EXCHANGE_CONFIRM_TYPES[kind],
                    "unknown_action", self.r.ui_recovery.last_evidence_ref,
                )
            return {"stage": f"{kind}_action", f"{kind}_state": "unknown", "skip_conversation": True, "pending_finish_result": "unknown"}
        return self._judge_exchange_return(
            state, conversation_key, kind, after,
            confirm_lease=lease, entry_lease=entry_lease,
        )

    def _observe_exchange_confirm(
        self, state: UnreadGraphState, lease: records.GraphActionLease,
        conversation_key: str, kind: str,
    ) -> dict[str, Any]:
        """确认已点未记结果：只读审核返回聊天后的请求中时钟。"""

        after = self._capture(state, kind, "after", f"{kind} 确认结果核对")
        if after is None:
            return {"stage": f"{kind}_action", f"{kind}_state": "unknown", "skip_conversation": True, "pending_finish_result": "unknown"}
        return self._judge_exchange_return(
            state, conversation_key, kind, after,
            confirm_lease=lease, entry_lease=None,
        )

    def _observe_exchange(
        self, state: UnreadGraphState, ref: ConversationRef, conversation_key: str,
        kind: str, entry: records.GraphActionLease, review: Any,
    ) -> dict[str, Any]:
        """入口已点未记结果或旧 unknown：只读判定，不重放入口点击。"""

        if review.action == "skip":
            return self._record_exchange_skip(state, ref, conversation_key, kind, entry, None)
        if entry.state == "reserved" and not entry.inflight and review.action == "execute":
            entry_frame = self._capture(state, kind, "current", f"{kind} 入口重判")
            if entry_frame is None:
                return {"stage": f"{kind}_action", **_pause(state, "visual_frame_unavailable", "chat")}
            try:
                fresh = self._reserve(EXCHANGE_ENTRY_TYPES[kind], conversation_key, ref)
            except records.RecordError as error:
                return {"stage": f"{kind}_action", **_pause(state, error.reason, "chat")}
            if fresh.hold is None and fresh.state == "reserved":
                return {"stage": f"{kind}_action", **_pause(state, "reservation_active", "chat")}
            return self._execute_exchange_entry(state, fresh, conversation_key, kind)
        return {"stage": f"{kind}_action", f"{kind}_state": "unknown", "skip_conversation": True, "pending_finish_result": "unknown"}

    def _judge_exchange_return(
        self, state: UnreadGraphState, conversation_key: str, kind: str, after: Any,
        *, confirm_lease: records.GraphActionLease | None,
        entry_lease: records.GraphActionLease | None,
        entry_taps: int = 1,
    ) -> dict[str, Any]:
        """只接受返回原聊天的请求中时钟；否则保留 unknown。"""

        status = classify_top_entry_labels(after.ui_xml or "").get(kind, "unknown")
        result = "performed" if status in {"requested", "done"} else "unknown"
        if confirm_lease is not None:
            if not self._record_graph(confirm_lease, result, conversation_key, {"action": kind, "step": "confirm", "status": status}, observed=confirm_lease.inflight or result == "performed"):
                return {"stage": f"{kind}_action", **_pause(state, "graph_action_record_failed", "chat")}
            self.r.counts[f"{kind}_{result}"] += 1
        elif entry_lease is not None:
            # 入口点击后无弹窗，只以请求中时钟判断；记录入口完成。
            if not self._record_graph(entry_lease, result, conversation_key, {"action": kind, "step": "entry", "status": status, "taps": entry_taps}, observed=False):
                return {"stage": f"{kind}_action", **_pause(state, "graph_action_record_failed", "chat")}
            self.r.counts[f"{kind}_{result}"] += 1
        if result != "performed":
            message_key = state.get("target_message_key")
            if isinstance(message_key, str):
                self._ensure_unknown_followup(
                    conversation_key, message_key,
                    (EXCHANGE_CONFIRM_TYPES[kind] if confirm_lease is not None
                     else EXCHANGE_ENTRY_TYPES[kind]),
                    "unknown_action", self.r.ui_recovery.last_evidence_ref,
                )
            return {"stage": f"{kind}_action", f"{kind}_state": "unknown", "skip_conversation": True, "pending_finish_result": "unknown"}
        self._stash_top_confirm_frame(conversation_key, after)
        return {"stage": f"{kind}_action", f"{kind}_state": "performed"}

    def _record_exchange_skip(
        self, state: UnreadGraphState, ref: ConversationRef, conversation_key: str,
        kind: str, entry: records.GraphActionLease | None,
        confirm: records.GraphActionLease | None,
    ) -> dict[str, Any]:
        """入口已显示请求中：入口与确认都记为已核实完成，不点击。"""

        try:
            entry_lease = entry or self._reserve(EXCHANGE_ENTRY_TYPES[kind], conversation_key, ref)
            confirm_lease = confirm or self._reserve(EXCHANGE_CONFIRM_TYPES[kind], conversation_key, ref)
        except records.RecordError as error:
            return {"stage": f"{kind}_action", **_pause(state, error.reason, "chat")}
        for lease, step in ((entry_lease, "entry"), (confirm_lease, "confirm")):
            if lease.state not in {"performed", "not_performed"}:
                if not self._record_graph(lease, "performed", conversation_key, {"action": kind, "step": step, "skipped": True}, observed=True):
                    return {"stage": f"{kind}_action", **_pause(state, "graph_action_record_failed", "chat")}
            if lease.hold is not None:
                lease.hold.release()
        return {"stage": f"{kind}_action", f"{kind}_state": "already_done"}




