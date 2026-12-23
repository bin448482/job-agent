"""构建、执行并汇总未读 HR 持久化工作流。"""

from .helpers import *
from .state import *
from .runtime import _UnreadRuntime
from .nodes import _UnreadGraphNodes
from .routes import *

def build_unread_graph(runtime: _UnreadRuntime, checkpointer: Any) -> Any:
    """编译未读 HR 正式业务图，节点串行并写入同步 SQLite 检查点。"""

    nodes = _UnreadGraphNodes(runtime)
    builder = StateGraph(UnreadGraphState)


    builder.add_node("admission", nodes.admission)
    builder.add_node("read_foreground", nodes.read_foreground)
    builder.add_node("switch_app", nodes.switch_app)
    builder.add_node("identify_page", nodes.identify_page)
    builder.add_node("load_target", nodes.load_target)
    builder.add_node("open_messages", nodes.open_messages)
    builder.add_node("apply_filter", nodes.apply_filter)
    builder.add_node("scan_list", nodes.scan_list)
    builder.add_node("scroll_list", nodes.scroll_list)
    builder.add_node("resume_pending", nodes.resume_pending)
    builder.add_node("restore_pending_filter", nodes.restore_filter)
    builder.add_node("open_capture", nodes.open_capture)
    builder.add_node("review_context_frame", nodes.review_context_frame)
    builder.add_node("infer_hr_intent", nodes.infer_hr_intent)
    builder.add_node(
        "review_top_entries_parallel",
        nodes.review_top_entries_parallel,
    )
    builder.add_node("infer_hr_intent_serial", nodes.infer_hr_intent_serial)
    builder.add_node("merge_conversation_results", nodes.merge_conversation_results)
    builder.add_node("audit_capture_failure", nodes.audit_capture_failure)
    builder.add_node("persist_conversation_results", nodes.persist_conversation_results)
    builder.add_node("decide", nodes.decide)
    builder.add_node("rejected_delete", nodes.rejected_delete)
    builder.add_node("review_top_entries", nodes.review_top_entries)
    builder.add_node("resume_action", nodes.resume_action)
    builder.add_node("wechat_action", nodes.wechat_action)
    builder.add_node("phone_action", nodes.phone_action)
    builder.add_node("confirm_top_entries", nodes.confirm_top_entries)
    builder.add_node("reply", nodes.reply)
    builder.add_node("finish_conversation", nodes.finish_conversation)
    builder.add_node("return_list", nodes.return_list)
    builder.add_node("restore_filter", nodes.restore_filter)
    builder.add_node("recover", nodes.recover)
    builder.add_node("finalize", nodes.finalize)

    builder.set_entry_point("admission")
    builder.add_conditional_edges("admission", _route_after_admission, {
        "read_foreground": "read_foreground", "finalize": "finalize",
    })
    builder.add_conditional_edges("read_foreground", _route_after_foreground, {
        "identify_page": "identify_page", "switch_app": "switch_app",
        "finalize": "finalize",
    })
    builder.add_conditional_edges("switch_app", _route_after_switch, {
        "identify_page": "identify_page", "finalize": "finalize",
    })
    builder.add_conditional_edges("identify_page", _route_after_identify, {
        "resume_pending": "resume_pending", "open_messages": "open_messages",
        "load_target": "load_target",
        "resume_action": "resume_action", "wechat_action": "wechat_action",
        "phone_action": "phone_action", "finalize": "finalize",
    })
    builder.add_edge("load_target", "open_capture")
    builder.add_conditional_edges("open_messages", _route_after_messages, {
        "apply_filter": "apply_filter", "finalize": "finalize",
        "resume_pending": "resume_pending", "restore_pending_filter": "restore_pending_filter",
    })
    builder.add_conditional_edges(
        "restore_pending_filter", lambda s: "finalize" if s.get("terminal") else "resume_pending",
        {"finalize": "finalize", "resume_pending": "resume_pending"},
    )
    builder.add_conditional_edges("apply_filter", _route_after_filter, {
        "scan_list": "scan_list", "resume_pending": "resume_pending",
        "finalize": "finalize",
    })
    builder.add_conditional_edges("scan_list", _route_after_scan, {
        "apply_filter": "apply_filter",
        "open_capture": "open_capture", "scroll_list": "scroll_list",
        "restore_filter": "restore_filter", "finalize": "finalize",
    })
    builder.add_conditional_edges("scroll_list", _route_after_scroll, {
        "scan_list": "scan_list", "restore_filter": "restore_filter",
        "finalize": "finalize",
    })
    builder.add_conditional_edges("resume_pending", _route_after_resume_capture, {
        "decide": "decide", "finish_conversation": "finish_conversation",
        "recover": "recover", "reply": "reply", "finalize": "finalize",
        "open_messages": "open_messages",
    })
    builder.add_conditional_edges("open_capture", _route_after_capture, {
        "review_context_frame": "review_context_frame",
        "infer_hr_intent": "infer_hr_intent",
        "review_top_entries_parallel": "review_top_entries_parallel",
        "decide": "decide", "finish_conversation": "finish_conversation",
        "recover": "recover", "reply": "reply", "finalize": "finalize",
    })
    # 三条只读分支（上下文审核、HR 意图、顶部入口联合审核）由 open_capture 在同一
    # superstep 并行启动；列表汇合边等待三者都结束再进入 merge_conversation_results。
    builder.add_edge(
        ["review_context_frame", "infer_hr_intent", "review_top_entries_parallel"],
        "merge_conversation_results",
    )
    builder.add_conditional_edges("merge_conversation_results", _route_after_merge, {
        "persist_conversation_results": "persist_conversation_results",
        "infer_hr_intent_serial": "infer_hr_intent_serial",
        "audit_capture_failure": "audit_capture_failure",
        "recover": "recover", "finalize": "finalize",
    })
    builder.add_conditional_edges(
        "audit_capture_failure", _route_after_serial_intent, {
            "recover": "recover", "finalize": "finalize",
            "merge_conversation_results": "merge_conversation_results",
        },
    )
    builder.add_conditional_edges(
        "infer_hr_intent_serial", _route_after_serial_intent, {
            "merge_conversation_results": "merge_conversation_results",
            "recover": "recover", "finalize": "finalize",
        })
    builder.add_conditional_edges(
        "persist_conversation_results", _route_after_persist, {
            "review_top_entries": "review_top_entries", "resume_action": "resume_action",
            "reply": "reply", "finish_conversation": "finish_conversation",
            "rejected_delete": "rejected_delete",
            "finalize": "finalize", "recover": "recover",
        })
    builder.add_conditional_edges("decide", _route_after_decide, {
        "review_top_entries": "review_top_entries", "resume_action": "resume_action",
        "reply": "reply", "finish_conversation": "finish_conversation",
        "rejected_delete": "rejected_delete",
        "finalize": "finalize",
    })
    builder.add_conditional_edges("rejected_delete", _route_after_rejected_delete, {
        "scan_list": "scan_list", "reply": "reply",
        "recover": "recover", "finalize": "finalize",
    })
    builder.add_conditional_edges("review_top_entries", _route_after_top_entries, {
        "resume_action": "resume_action", "reply": "reply",
        "recover": "recover", "finalize": "finalize",
    })
    builder.add_conditional_edges("resume_action", lambda s: _route_after_action(s, "resume"), {
        "wechat_action": "wechat_action",
        "finish_conversation": "finish_conversation",
        "finalize": "finalize",
    })
    builder.add_conditional_edges("wechat_action", lambda s: _route_after_action(s, "wechat"), {
        "phone_action": "phone_action",
        "finish_conversation": "finish_conversation",
        "finalize": "finalize",
    })
    builder.add_conditional_edges("phone_action", lambda s: _route_after_action(s, "phone"), {
        "confirm_top_entries": "confirm_top_entries",
        "reply": "reply",
        "finish_conversation": "finish_conversation",
        "finalize": "finalize",
    })
    builder.add_conditional_edges("confirm_top_entries", _route_after_top_confirm, {
        "reply": "reply", "recover": "recover", "finalize": "finalize",
    })
    builder.add_conditional_edges("reply", _route_after_reply, {
        "decide": "decide", "finish_conversation": "finish_conversation",
        "finalize": "finalize",
    })
    builder.add_conditional_edges("finish_conversation", _route_after_finish, {
        "return_list": "return_list", "finalize": "finalize",
    })
    builder.add_conditional_edges("return_list", _route_after_return, {
        "scan_list": "scan_list", "restore_filter": "restore_filter",
        "finalize": "finalize", "apply_filter": "apply_filter",
    })
    builder.add_conditional_edges("restore_filter", _route_after_restore, {
        "finalize": "finalize",
    })
    builder.add_conditional_edges("recover", _route_after_recover, {
        "identify_page": "identify_page", "open_messages": "open_messages",
        "scan_list": "scan_list", "open_capture": "open_capture",
        "review_top_entries": "review_top_entries", "rejected_delete": "rejected_delete",
        "reply": "reply", "resume_pending": "resume_pending",
        "finalize": "finalize",
    })
    builder.add_edge("finalize", END)
    return builder.compile(checkpointer=checkpointer)

def _base_counts() -> dict[str, int]:
    """初始化本次运行的脱敏计数。"""

    keys = (
        "discovered", "opened", "evidence_saved", "decisions", "replies_sent",
        "holding_sent", "no_reply", "human_tasks_created", "human_tasks_pending",
        "input_method_restored", "input_method_restore_failed", "system_skipped",
        "unknown_skipped", "switched", "switch_failures", "filter_applied",
        "filter_restored", "resumed_pending", "new_inbound_captured",
        "recovery_events", "recovery_executed",
        "resume_performed", "resume_not_performed", "resume_unknown",
        "resume_reconciled", "resume_not_authorized",
        "wechat_performed", "wechat_not_performed", "wechat_unknown",
        "wechat_reconciled", "wechat_not_authorized",
        "wechat_entry_performed", "wechat_entry_not_performed",
        "wechat_confirm_performed", "wechat_confirm_not_performed",
        "phone_performed", "phone_not_performed", "phone_unknown",
        "phone_reconciled", "phone_not_authorized",
        "phone_entry_performed", "phone_entry_not_performed",
        "phone_confirm_performed", "phone_confirm_not_performed",
        "reply_send_reconciled", "top_entry_evidence_stale",
        "resume_joint_hold", "wechat_joint_hold", "phone_joint_hold",
        "skipped_below_floor", "already_answered_skipped", "cleared_preexisting_filter",
        "top_entry_unconfirmed", "action_unknown_continued",
        "resume_stale_abandoned",
        "visual_review_skipped", "visual_review_fallback",
        "rejected_deleted", "rejected_delete_not_performed",
        "rejected_delete_unknown", "rejected_delete_not_authorized",
        "rejected_delete_skipped",
    )
    return {key: 0 for key in keys}

def _status_from_runtime(runtime: _UnreadRuntime, final_state: dict[str, Any]) -> tuple[str, str | None]:
    """从终态或运行时记录推导本次运行状态与原因。"""

    status = str(final_state.get("status") or runtime.counts.get("_status") or "completed")
    reason = final_state.get("reason")
    if reason is None:
        reason = runtime.counts.get("_reason_text")
    if status == "completed":
        unresolved = len(records.unresolved_unread_discoveries(runtime.ctx.connection))
        if unresolved:
            status, reason = "partial", reason or "unread_items_pending"
        elif runtime.counts.get("_status") == "partial":
            status, reason = "partial", runtime.counts.get("_reason_text")
    return status, reason

def _result_payload(
    runtime: _UnreadRuntime, final_state: dict[str, Any], *, resumed: bool,
    created: bool, checkpoint_file: Path,
) -> dict[str, Any]:
    """构造不含聊天正文、模型原文或证据绝对路径的单行结果。"""

    status, reason = _status_from_runtime(runtime, final_state)
    counts = dict(runtime.counts)
    for key in ("_status", "_reason", "_reason_text", "_page"):
        counts.pop(key, None)
    counts["human_tasks_pending"] = records.pending_hr_followup_count(
        runtime.ctx.connection
    )
    action_counts = records.graph_action_counts(
        runtime.ctx.connection, runtime.ctx.operation_id
    )
    # 列表覆盖未证明时保留可重试 partial，同时向调度层暴露脱敏覆盖标记/视口计数。
    coverage_unproven = bool(final_state.get("coverage_unproven")) or reason in {
        "list_coverage_unproven", "list_scroll_no_progress",
    }
    seen_viewports = final_state.get("seen_viewports")
    observed_viewports = len(seen_viewports) if isinstance(seen_viewports, list) else 0
    payload: dict[str, Any] = {
        "workflow": "unread_messages",
        "operation_id": runtime.ctx.operation_id,
        "thread_id": runtime.ctx.operation_id,
        "thread_created": created,
        "resumed": resumed,
        "status": status,
        "reason": reason,
        "response_mode": final_state.get("response_mode"),
        "intent": final_state.get("intent"),
        "conversation_key": final_state.get("conversation_key"),
        "message_key": final_state.get("target_message_key"),
        "stage": final_state.get("stage"),
        "recover_stage": final_state.get("recover_stage"),
        "recovery_reason": final_state.get("recover_reason"),
        "recovery_attempts": runtime.ui_recovery.attempts,
        "scan_scope": "complete" if status == "completed" else "observed_viewports",
        "coverage_unproven": coverage_unproven,
        "observed_viewports": observed_viewports,
        "pending_fact_questions": len(runtime.pending_fact_keys),
        "counts": counts,
        "action_counts": action_counts,
        "unread_remaining": None,
        "unresolved_pending": len(
            records.unresolved_unread_discoveries(runtime.ctx.connection)
        ),
        "final_page": final_state.get("page_kind") or runtime.counts.get("_page") or "unknown",
        "runtime_recovery": runtime.recovery,
        "input_method_restore": {
            "restored": runtime.counts["input_method_restored"],
            "failed_or_unconfirmed": runtime.counts["input_method_restore_failed"],
        },
        "checkpoint": runtime.checkpoint.summary(),
        "checkpoint_path": str(checkpoint_file),
        # 阶段计时的脱敏字典：只含阶段名、单调起止、耗时/等待毫秒与状态词，
        # 不含聊天正文、模型原文、截图字节或证据绝对路径。
        "phase_timings": runtime.phase_timing_payload(),
    }
    if runtime.max_conversations is not None:
        payload["execution_mode"] = "decision"
        payload["conversation_limit"] = runtime.max_conversations
        payload["capture_count"] = runtime.counts["opened"]
    return payload

def run_unread_graph(
    connection: sqlite3.Connection,
    *,
    ctx: RunContext,
    actions: BossActions,
    settings: Settings,
    profile: Any,
    business_db_path: str | Path,
    authorize_replies: bool = False,
    authorize_resume: bool = False,
    authorize_wechat: bool = False,
    authorize_phone: bool = False,
    authorize_delete_rejected: bool = False,
    keyboard_package: str,
    transport: Any = None,
    prompt_dir: str | None = None,
    decision_adapter: Callable[..., Any] | None = None,
    holding_adapter: Callable[..., Any] | None = None,
    max_conversations: int | None = None,
    target_conversation: str | None = None,
    recovery_dir: str | Path | None = None,
    recovery_budget: int = 2,
    max_seconds: int | None = 600,
    recursion_limit: int | None = None,
) -> dict[str, Any]:
    """同步执行未读正式图：复用根 operation 线程，检查点按业务库隔离。

    ``max_seconds=None`` 表示本次未读不设总时效；图递归上限仍保持有限，
    单次设备调用和恢复/历史滚动等局部边界不变。
    """

    if max_seconds is not None and (type(max_seconds) is not int or max_seconds <= 0):
        raise records.RecordError("max_seconds_invalid")
    if type(authorize_replies) is not bool:
        raise records.RecordError("reply_authorization_invalid")
    if type(authorize_delete_rejected) is not bool:
        raise records.RecordError("rejected_delete_authorization_invalid")
    if max_conversations is not None and (
        type(max_conversations) is not int or max_conversations <= 0
    ):
        raise records.RecordError("max_conversations_invalid")
    if target_conversation is not None and (
        not isinstance(target_conversation, str) or not target_conversation.strip()
    ):
        raise records.RecordError("conversation_key_invalid")
    if profile is None:
        raise records.RecordError("profile_required")
    if decision_adapter is None or holding_adapter is None:
        from ..hr_decision import decide_hr_intent, generate_holding_message

        decision_adapter = decision_adapter or decide_hr_intent
        holding_adapter = holding_adapter or generate_holding_message

    records.require_hr_capture_schema(connection)
    root_operation, created = records.ensure_root_operation(
        connection,
        workflow_id=records.HR_WORKFLOW_ID,
        platform="boss",
        operation_id=ctx.operation_id,
    )
    root_ctx = ctx if root_operation == ctx.operation_id else replace(
        ctx, operation_id=root_operation
    )
    previous = records.latest_unread_checkpoint(connection)
    checkpoint = CheckpointStore(root_ctx, previous)
    evidence_root = (
        Path(recovery_dir) if recovery_dir is not None
        else Path(settings.trace_log_dir).parent / "recovery"
    )
    ui_recovery = UnreadRecovery(
        ctx=root_ctx,
        actions=actions,
        settings=settings,
        checkpoint=checkpoint,
        evidence_root=evidence_root,
        budget=recovery_budget,
        transport=transport,
        prompt_dir=prompt_dir,
    )
    runtime = _UnreadRuntime(
        ctx=root_ctx,
        actions=actions,
        settings=settings,
        profile=profile,
        authorize_replies=authorize_replies,
        authorize_delete_rejected=bool(authorize_delete_rejected),
        authorize_actions={
            "resume": bool(authorize_resume),
            "wechat": bool(authorize_wechat),
            "phone": bool(authorize_phone),
        },
        keyboard_package=keyboard_package,
        decision_adapter=decision_adapter,
        holding_adapter=holding_adapter,
        transport=transport,
        prompt_dir=prompt_dir,
        business_db_path=business_db_path,
        checkpoint=checkpoint,
        ui_recovery=ui_recovery,
        visual=VisualEvidenceStore(evidence_root, root_ctx.operation_id),
        counts=_base_counts(),
        recovery={
            "attempts": 0,
            "events": [],
            "filter_restore": {"status": "not_required", "reason": None},
            "ui_recovery": None,
        },
        max_conversations=max_conversations,
        max_seconds=max_seconds,
    )
    config = graph_config(
        root_operation,
        recursion_limit=(
            recursion_limit
            if recursion_limit is not None
            else 50_000 if max_seconds is None
            else max(1000, min(50_000, max_seconds * 20))
        ),
    )
    checkpoint_file = checkpoint_path(business_db_path)
    resumed = False
    final_state: dict[str, Any]
    try:
        with checkpoint_session(business_db_path) as saver:
            graph = build_unread_graph(runtime, saver)
            snapshot = graph.get_state(config)
            values = dict(snapshot.values or {})
            if values.get("finished") and values.get("status") in {"completed", "partial", "failed"}:
                final_state = values
            elif values:
                # 重启/中断恢复统一从入口重新进入：先读前台，再按数据库中的
                # pending 发现和未决动作回到原业务断点；业务动作按稳定键去重。
                resumed = True
                seed_target = previous.get("target") if previous else None
                initial = {
                    "workflow": UNREAD_GRAPH_WORKFLOW_ID,
                    "operation_id": root_operation,
                    "thread_id": root_operation,
                    "stage": "start",
                    "resumed": True,
                    "finished": False,
                    "terminal": None,
                    "pause_reason": None,
                    "status": "completed",
                    "reason": None,
                    "switch_attempts": 0,
                    "max_switch_attempts": 2,
                    "conversation_attempts": 0,
                    "max_conversations": max_conversations,
                    "target_conversation": target_conversation,
                    # 续跑重新识页/采集；恢复请求只由本次真实失败重新产生。
                    "recover_stage": None,
                    "recover_expected_page": None,
                    "recover_reason": None,
                    "recover_target_stage": None,
                    "recover_device_failure": None,
                    "handled": list(values.get("handled") or []),
                    "seen_viewports": list(values.get("seen_viewports") or []),
                    "observed_rows": list(values.get("observed_rows") or []),
                    "owner_operation_id": root_operation,
                    "target": seed_target if isinstance(seed_target, dict) else None,
                    "conversation_key": previous.get("conversation_key") if previous else None,
                    "capture_key": previous.get("capture_key") if previous else None,
                    "observation_key": previous.get("observation_key") if previous else None,
                    "pending_decision_id": (
                        previous.get("pending_decision_id") if previous else None
                    ),
                    "target_message_key": (
                        previous.get("target_message_key") if previous else None
                    ),
                    "counts": _base_counts(),
                }
                final_state = dict(graph.invoke(initial, config))
            else:
                initial = {
                    "workflow": UNREAD_GRAPH_WORKFLOW_ID,
                    "operation_id": root_operation,
                    "thread_id": root_operation,
                    "stage": "start",
                    "resumed": False,
                    "finished": False,
                    "terminal": None,
                    "pause_reason": None,
                    "status": "completed",
                    "reason": None,
                    "switch_attempts": 0,
                    "max_switch_attempts": 2,
                    "conversation_attempts": 0,
                    "max_conversations": max_conversations,
                    "target_conversation": target_conversation,
                    "counts": _base_counts(),
                }
                final_state = dict(graph.invoke(initial, config))
    except Exception:
        # 图执行异常也写入失败终态，避免 operation 永远停在空终态。
        try:
            existing = connection.execute(
                "SELECT final_status FROM operation_records WHERE operation_id = ?",
                (root_operation,),
            ).fetchone()
            if existing is None or existing[0] in {None, "paused"}:
                records.finalize_operation(
                    root_ctx,
                    status="failed",
                    reason="graph_execution_failed",
                    completed=runtime.counts["replies_sent"],
                    detail={
                        "replies_sent": runtime.counts["replies_sent"],
                        "human_tasks_pending": records.pending_hr_followup_count(
                            connection
                        ),
                        "runtime_recovery": runtime.recovery,
                        "graph": True,
                    },
                )
        except Exception:
            pass
        payload = _result_payload(
            runtime,
            {"status": "failed", "reason": "graph_execution_failed", "stage": "graph_execution"},
            resumed=resumed, created=created, checkpoint_file=checkpoint_file,
        ) | {"reason": "graph_execution_failed"}
        return payload
    finally:
        runtime.recovery["ui_recovery"] = ui_recovery.summary()
        runtime.counts["human_tasks_pending"] = records.pending_hr_followup_count(
            connection
        )
    try:
        finalized = connection.execute(
            "SELECT final_status FROM operation_records WHERE operation_id = ?",
            (root_operation,),
        ).fetchone()
        if finalized is not None and finalized[0] not in {None, "paused"}:
            # 终态 operation 不再续跑，回收对应检查点线程；暂停线程保留供恢复。
            prune_checkpoint_threads(checkpoint_file, [root_operation])
    except Exception:
        pass
    payload = _result_payload(
        runtime, final_state, resumed=resumed, created=created,
        checkpoint_file=checkpoint_file,
    )
    return payload


__all__ = ["build_unread_graph", "_base_counts", "_status_from_runtime", "_result_payload", "run_unread_graph"]
