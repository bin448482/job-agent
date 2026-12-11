"""未读 HR 正式 workflow 的同步 LangGraph：从首次前台读取驱动到批次收尾。

图内节点依次完成业务准入、首次前台读取、切换后复核、识页、导航消息页、原筛选
记录与应用、列表循环挑选、打开并持久化双方上下文、基于已存上下文做 HR 语义
判断、三个顶部动作、最终文本回复、异常单步恢复、返回列表、筛选恢复与收尾。
图外只做静态预检、依赖装配、单行 JSON/退出码和资源释放。

业务事实仍写入现有 SQLite 九表：每次采集是独立快照，顶部动作按会话+动作类型
在通用 ``graph_action`` 记录中去重，文本回复按入站消息键在 ``hr_reply`` 中预留
和核销。图状态只保存稳定键、枚举和计数，不保存聊天正文、截图字节或模型原文。
"""

from __future__ import annotations

import functools
import hashlib
import json
import secrets
import sqlite3
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, TypedDict

from langgraph.graph import END, StateGraph

from actions.boss import BossActionError, BossActions, ListPage, PageKind, PageState, RecoveryEvidence
from actions.boss.shortcuts import (
    SHORTCUT_LABELS,
    classify_top_entry_labels,
    resume_already_sent,
)
from actions.device.interface import DeviceError
from actions.boss.messages import (
    ConversationKind,
    ConversationRef,
    ConversationSummary,
    _verify_chat_identity,
    conversation_identity,
)
from actions.device.trace import trace_unavailable_marker
from config.settings import Settings
from workflows import monitor, records
from workflows.context import RunContext

from .checkpoint import CheckpointStore, target_payload
from .graph_runtime import checkpoint_path, checkpoint_session, graph_config
from .unread_capture import (
    begin_capture_unread,
    begin_resume_unread,
    collect_capture,
    commit_capture,
    load_saved_conversation_ref,
    message_key_for,
    prepare_capture,
)
from .unread_recovery import UnreadRecovery, save_evidence
from .unread_visual import (
    CapturedFrame,
    VisualEvidenceStore,
    capture_frame,
    frame_from_evidence,
    review_stage,
    review_top_entries as run_top_entry_review,
)

if True:  # 延迟导入业务 helper，避免与 unread_messages 入口形成循环。
    from .unread_messages import (
        _UnreadWorkflowPause,
        _capture_view,
        _decision_record,
        _disclosure_status,
        _model_result,
        _open_messages_with_recovery,
        _outbound_record,
        _pending_target,
        _previous_decision,
        _read_message_list,
        _task_record,
        _timeout,
    )


UNREAD_GRAPH_WORKFLOW_ID = records.HR_WORKFLOW_ID
# 交换动作的入口与确认是两个独立预留步骤，各自记录 inflight 与结果。
EXCHANGE_ENTRY_TYPES = {
    "wechat": "unread_wechat_entry",
    "phone": "unread_phone_entry",
}
EXCHANGE_CONFIRM_TYPES = {
    "wechat": "unread_wechat_confirm",
    "phone": "unread_phone_confirm",
}
REPLY_INPUT_TYPE = "unread_reply_input"
REPLY_SEND_TYPE = "unread_reply_send"
ATTACHMENT_CONTACT_CONFIRMATION = "简历已经发您了，方便的话我们可以进一步沟通。"
# 恢复旧发现时这些错误表示目标已无法唯一定位，属不可恢复：放弃该发现并继续新扫描，
# 否则一次中断会让后续每一批都停在 resume_pending。
_RESUME_ABANDON_REASONS = frozenset({
    "identity_mismatch",
    "identity_unavailable",
    "identity_ambiguous",
    "pending_identity_unavailable",
})
_TOP_REVIEW_POINTS = {
    "resume": "unread_resume",
    "wechat": "unread_wechat",
    "phone": "unread_phone",
}


class UnreadGraphState(TypedDict, total=False):
    """图内可持久化的稳定编排字段；不含聊天正文、图片字节或设备句柄。"""

    workflow: str
    operation_id: str
    thread_id: str
    owner_operation_id: str
    stage: str
    resumed: bool
    finished: bool
    status: str
    reason: str | None
    terminal: str | None
    pause_reason: str | None
    foreground: str
    foreground_package: str | None
    foreground_activity: str | None
    page_kind: str
    page_snapshot_handle: str | None
    surface_action: str | None
    entry_mode: str
    abandon_reason: str | None
    target_conversation: str | None
    action_confirmation_pending: bool
    pending_decision_id: int | None
    switch_attempts: int
    max_switch_attempts: int
    original_filter_active: bool | None
    current_filter_active: bool | None
    filter_control_absent: bool
    scan_direction: str
    filter_touched: bool
    filter_listing_handle: str | None
    restore_filter_listing_handle: str | None
    coverage_unproven: bool
    seen_viewports: list[str]
    observed_rows: list[str]
    handled: list[str]
    candidate: dict[str, Any] | None
    conversation_attempts: int
    max_conversations: int | None
    target: dict[str, Any] | None
    observation_key: str | None
    capture_key: str | None
    conversation_key: str | None
    capture_result: str | None
    capture_frame_ref: str | None
    capture_handle: str | None
    capture_review_result: dict[str, Any] | None
    hr_decision_result: dict[str, Any] | None
    top_authorized: bool
    top_entry_result: dict[str, Any] | None
    top_entry_confirmed: bool
    # 并行分支因无法纯本地复用采集帧而把顶部联合审核推迟给串行节点。
    top_entry_parallel_deferred: bool
    inbound_keys: list[str]
    target_message_key: str | None
    decision_saved: bool
    skip_top_actions: bool
    response_mode: str | None
    intent: str | None
    rejected_delete_continue: bool
    rejected_delete_result: str | None
    reply_text_present: bool
    resume_state: str | None
    wechat_state: str | None
    phone_state: str | None
    reply_state: str | None
    pending_finish_result: str | None
    finish_leave_open: bool
    recover_stage: str | None
    recover_expected_page: str | None
    recover_reason: str | None
    recover_target_stage: str | None
    recover_device_failure: dict[str, Any] | None
    counts: dict[str, int]
    action_counts: dict[str, int]
    final_page: str


@dataclass
class _UnreadRuntime:
    """保存图节点共享的已装配依赖；不进入图状态。"""

    ctx: RunContext
    actions: BossActions
    settings: Settings
    profile: Any
    authorize_replies: bool
    authorize_delete_rejected: bool
    authorize_actions: dict[str, bool]
    keyboard_package: str
    decision_adapter: Callable[..., Any] | None
    holding_adapter: Callable[..., Any] | None
    transport: Any
    prompt_dir: str | None
    business_db_path: str | Path
    checkpoint: CheckpointStore
    ui_recovery: UnreadRecovery
    visual: VisualEvidenceStore
    counts: dict[str, int]
    recovery: dict[str, Any]
    max_conversations: int | None
    max_seconds: int
    scratch: dict[str, Any] = field(default_factory=dict)
    scratch_order: list[str] = field(default_factory=list)
    # 两个只读分支在不同工作线程中会同时读写本进程 scratch/reviews；
    # 用锁保护这两个内存容器，业务库与证据序号仍只在串行节点使用。
    scratch_lock: Any = field(default_factory=threading.Lock)
    # 本进程内保存含聊天正文/草稿的采集与决定结果；键为不可逆随机句柄，
    # 只出现在图状态的短引用里，绝不进入检查点。
    scratch_limit: int = 32
    # 只读视觉审核结果按证据引用暂存，供串行持久化节点写审核记录；
    # 值含脱敏观察与帧引用，不含聊天正文。
    reviews: dict[str, Any] = field(default_factory=dict)
    # 阶段计时结果；只存枚举阶段、单调起止、耗时/等待与状态，不含正文或路径。
    phase_timings: list[dict[str, Any]] = field(default_factory=list)
    # 顶部联合审核三入口状态按会话暂存，供三个串行动作节点分别消费，避免重复审核。
    top_entries: dict[str, Any] = field(default_factory=dict)
    # 筛选审核期间并发读取的列表；仅供紧随其后的 scan_list 复用，避免二次设备读取。
    prefetched_listing: Any = None
    # 只读监控事件日志；为 None 时所有 emit 调用均为空操作，不改变业务行为。
    journal: monitor.Journal | None = None
    # 本批次决定中出现的唯一缺失事实键；只计数、不进图状态或检查点。
    pending_fact_keys: set[str] = field(default_factory=set)
    # 最后一个顶部动作完成后的证据帧（按会话键），供最终联合确认复用，
    # 避免在同一聊天页上再采集一次；只存本进程，不进图状态或检查点。
    top_confirm_frame: Any = None

    def owner_ctx(self, state: UnreadGraphState) -> RunContext:
        """返回当前会话事实写入所属的 operation 上下文。"""

        owner = state.get("owner_operation_id") or self.ctx.operation_id
        if owner == self.ctx.operation_id:
            return self.ctx
        return replace(self.ctx, operation_id=owner)

    def put_scratch(self, value: Any) -> str:
        """把含敏感正文的本次运行结果存入本进程存储，返回不可逆随机句柄。"""

        handle = secrets.token_hex(16)
        with self.scratch_lock:
            self.scratch[handle] = value
            self.scratch_order.append(handle)
            while len(self.scratch_order) > self.scratch_limit:
                self.scratch.pop(self.scratch_order.pop(0), None)
        return handle

    def get_scratch(self, handle: str | None) -> Any:
        """按句柄取回本次运行结果；句柄缺失表示进程重启需重算。"""

        if not isinstance(handle, str):
            return None
        with self.scratch_lock:
            return self.scratch.get(handle)

    def drop_scratch(self, handle: str | None) -> None:
        """在持久化完成后释放含敏感正文的本次运行结果。"""

        if not isinstance(handle, str):
            return
        with self.scratch_lock:
            self.scratch.pop(handle, None)
            if handle in self.scratch_order:
                self.scratch_order.remove(handle)

    def put_review(self, frame_ref: str, value: Any) -> None:
        """暂存一次只读审核的脱敏结果，供串行节点写审核记录。"""

        with self.scratch_lock:
            self.reviews[frame_ref] = value

    def pop_review(self, frame_ref: Any) -> Any:
        """取出并移除一次审核结果；供串行持久化节点使用。"""

        with self.scratch_lock:
            return self.reviews.pop(frame_ref, None) if isinstance(frame_ref, str) else None

    def record_phase(
        self, phase: str, started_at: float, status: str, *, wait_ms: float | None = None,
    ) -> None:
        """结束某阶段并追加一条脱敏计时；起点由调用方用真实单调时钟给出。

        只写阶段名、单调起点/终点、毫秒耗时、可选等待毫秒与稳定状态词，不含聊天
        正文、模型原文、截图字节或证据绝对路径。可在工作线程中安全调用。
        """

        ended = time.monotonic()
        entry: dict[str, Any] = {
            "phase": phase,
            "started_at": started_at,
            "ended_at": ended,
            "duration_ms": round((ended - started_at) * 1000.0, 3),
            "status": status,
        }
        if wait_ms is not None:
            entry["wait_ms"] = round(max(0.0, wait_ms), 3)
        with self.scratch_lock:
            self.phase_timings.append(entry)

    def phase_timing_payload(self) -> dict[str, list[dict[str, Any]]]:
        """把阶段计时按阶段名聚合为脱敏字典，供结果 JSON 输出。"""

        grouped: dict[str, list[dict[str, Any]]] = {}
        with self.scratch_lock:
            for entry in self.phase_timings:
                grouped.setdefault(str(entry.get("phase")), []).append(dict(entry))
        return grouped

    def latest_phase_end(self, phases: tuple[str, ...]) -> float | None:
        """返回指定阶段中最近一次结束时刻，用于计算汇合等待。"""

        with self.scratch_lock:
            ends = [
                float(entry["ended_at"])
                for entry in self.phase_timings
                if entry.get("phase") in phases and "ended_at" in entry
            ]
        return max(ends) if ends else None

    def put_top_entries(
        self, conversation_key: str, states: dict[str, Any], *,
        capture_key: Any, evidence_ref: str, overall_route: str,
    ) -> None:
        """按会话暂存联合审核三入口状态，并绑定其依据的采集键、帧引用与整体结论。"""

        with self.scratch_lock:
            self.top_entries[conversation_key] = {
                "states": dict(states), "touched": False,
                "capture_key": capture_key, "evidence_ref": evidence_ref,
                "overall_route": overall_route,
            }

    def get_top_entries(self, conversation_key: Any) -> Any:
        """取回该会话的联合审核缓存（含是否已被后续动作改变页面）。"""

        if not isinstance(conversation_key, str):
            return None
        with self.scratch_lock:
            return self.top_entries.get(conversation_key)

    def mark_top_touched(self, conversation_key: Any) -> None:
        """某顶部入口点击可能已改变页面后，标记缓存授权失效，后续入口须重新核验。"""

        if not isinstance(conversation_key, str):
            return
        with self.scratch_lock:
            cache = self.top_entries.get(conversation_key)
            if isinstance(cache, dict):
                cache["touched"] = True

    def drop_top_entries(self, conversation_key: Any) -> None:
        """会话收尾后释放联合审核缓存，避免跨会话误用旧状态。"""

        if not isinstance(conversation_key, str):
            return
        with self.scratch_lock:
            self.top_entries.pop(conversation_key, None)

    def stash_prefetched_listing(self, listing: Any) -> None:
        """暂存筛选动作或审核期间已读的列表，供紧随其后的 scan_list 一次复用。"""

        with self.scratch_lock:
            self.prefetched_listing = listing

    def take_prefetched_listing(self) -> Any:
        """取出并清空暂存的列表；无暂存时返回 None，调用方回退到正常设备读取。"""

        with self.scratch_lock:
            listing = self.prefetched_listing
            self.prefetched_listing = None
            return listing


def _pause(state: UnreadGraphState, reason: str, page: str | None = None) -> dict[str, Any]:
    """构造暂停终态并保留可续接的根 operation。"""

    return {
        "terminal": "paused",
        "pause_reason": reason,
        "status": "paused",
        "reason": reason,
        "finished": False,
        **({"page_kind": page} if page else {}),
    }


def _skip_top_actions(parameters: dict[str, Any]) -> bool:
    """判断本次决定是否跳过顶部三动作；兼容尚未写入新字段的旧决定记录。

    ``HrDecision.skip_top_actions`` 为真时 ``unread_messages._model_result`` 整理
    出的审计参数不一定携带该键，因此同时承认与之一并写入的 ``below_salary_floor``
    原因码，保证旧库与旧检查点不会因缺字段而误点顶部入口。
    """

    if parameters.get("skip_top_actions") is True:
        return True
    return "below_salary_floor" in (parameters.get("human_reason_codes") or [])


class _CaptureReviewBlocked(Exception):
    """采集后审核未通过：携带暂停/恢复节点结果退出，阻止正式消息与完整快照落库。"""

    def __init__(self, result: dict[str, Any]) -> None:
        """保存要由原业务节点返回的暂停或恢复结果。"""

        self.result = result
        super().__init__(str(result.get("reason") or "capture_review_blocked"))


def _identity_key(ref: ConversationRef | None) -> str | None:
    """把会话身份收敛成稳定的本运行去重键。"""

    if ref is None:
        return None
    identity = conversation_identity(ref)
    return "|".join(identity) if identity else None


def _attachment_confirmation_authorized(state: UnreadGraphState) -> bool:
    """判断本次会话是否授权至少一个顶部动作，允许先生成固定确认语。"""

    return bool(state.get("top_authorized"))


def _action_confirmation_required(parameters: dict[str, Any]) -> bool:
    """仅对附件/联系方式单一人工原因延迟最终回复决定。

    模型可能把附件/联系方式请求判为 human_review，也可能直接判为 none；两种模式
    都在顶部动作授权后允许使用固定确认句，其他人工原因或混合原因不覆盖。
    """

    reason_codes = parameters.get("human_reason_codes")
    return (
        parameters.get("response_mode") in {"human_review", "none"}
        and parameters.get("intent") == "needs_human"
        and isinstance(reason_codes, list)
        and bool(reason_codes)
        and set(reason_codes).issubset({
            "attachment_action_requires_todo", "contact_exchange_requires_todo",
        })
    )


def _confirmation_reply_text(
    text: str, connection: sqlite3.Connection, capture_key: Any, profile: Any,
) -> str | None:
    """为固定动作确认语按本次快照状态追加披露句并核对正文边界。"""

    capture = records.load_hr_capture(connection, capture_key) if isinstance(capture_key, str) else None
    if capture is None:
        return None
    from .hr_decision import _append_disclosure

    disclosure_status = _disclosure_status(capture, profile)
    reply = (
        _append_disclosure(text, profile.identity.disclosure)
        if disclosure_status in {"unknown", "not_disclosed"} else text
    )
    if not reply or len(reply) > 1_000 or any(character.isdigit() for character in reply):
        return None
    return reply


def _summary_payload(row: ConversationSummary) -> dict[str, Any]:
    """把选中行压缩为可持久化的稳定字段，不含预览正文。"""

    ref = row.ref
    return {
        "ref": dict(target_payload(ref) or {}),
        "unread_evidence": row.unread_evidence,
        "kind_evidence": list(row.kind_evidence),
        "row_evidence": list(row.row_evidence),
        "unread_count": row.unread_count,
        "unread": row.unread,
        "filter_source": row.filter_source,
    }


def _summary_from_payload(payload: dict[str, Any]) -> ConversationSummary:
    """从图状态中的稳定行字段重建待打开会话摘要。"""

    data = payload.get("ref") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise records.RecordError("candidate_identity_unavailable")
    try:
        ref = ConversationRef.from_payload(data)
    except TypeError as error:
        raise records.RecordError("candidate_identity_unavailable") from error
    return ConversationSummary(
        ref=ref,
        unread=payload.get("unread", True) is True,
        kind=ConversationKind.HR,
        unread_count=payload.get("unread_count"),
        unread_evidence=str(payload.get("unread_evidence") or "row_unread_marker"),
        kind_evidence=tuple(payload.get("kind_evidence") or ()),
        row_evidence=tuple(payload.get("row_evidence") or ()),
        filter_source=payload.get("filter_source"),
    )


def _ref_from_state(state: UnreadGraphState) -> ConversationRef | None:
    """从图状态恢复目标会话身份；字段不合法时不猜测。"""

    data = state.get("target")
    if not isinstance(data, dict):
        return None
    try:
        return ConversationRef.from_payload(data)
    except TypeError:
        return None


def _timed(phase: str) -> Callable[[Callable[..., dict[str, Any]]], Callable[..., dict[str, Any]]]:
    """包装图节点，用真实单调时钟记录该阶段耗时与结束状态。

    只在节点确实执行时计时：被跳过（返回空字典）的节点仍会记录一个零耗时的 ok
    条目，便于比较阶段是否真实发生；状态取自节点结果里的 ``stage``/暂停原因，不含
    聊天正文、模型原文或证据路径。
    """

    def decorator(func: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
        """返回带计时的同名节点函数。"""

        @functools.wraps(func)
        def wrapper(self: Any, state: UnreadGraphState) -> dict[str, Any]:
            """记录阶段起点、执行节点，并按结果写入脱敏耗时条目。"""

            started = time.monotonic()
            try:
                result = func(self, state)
            except Exception:
                self.r.record_phase(phase, started, "error")
                raise
            if result.get("terminal") == "paused":
                status = "pause"
            elif result.get("recover_stage"):
                status = "recover"
            else:
                status = "ok"
            self.r.record_phase(phase, started, status)
            return result

        return wrapper

    return decorator


# 并行只读分支的稳定 branch 名；观察器据此把同一 superstep 的两条时间线分别显示。
_PARALLEL_BRANCHES = {
    "review_context_frame": "context_review",
    "infer_hr_intent": "hr_intent",
    "review_top_entries_parallel": "top_entries",
}
# 停止哨兵不阻断这些收尾节点：它们不启动新的设备业务动作，用于干净结束与保留现场。
_STOP_EXEMPT_NODES = frozenset({"finalize", "restore_filter", "finish_conversation"})


def _node_monitor(
    name: str, func: Callable[..., dict[str, Any]], journal: monitor.Journal | None,
) -> Callable[[UnreadGraphState], dict[str, Any]]:
    """包装图节点：发 node.start/node.end、记录耗时与分支，并在边界检查停止哨兵。

    只读观察：任何 emit 失败都被 ``Journal`` 吞掉，绝不改变业务结果。命中停止哨兵时
    在节点入口返回 ``terminal=stopped`` 的干净停止结果，不开始新动作；收尾类节点不受
    影响，仍负责落终态与保留可续接现场。
    """

    branch = _PARALLEL_BRANCHES.get(name)

    def wrapped(state: UnreadGraphState) -> dict[str, Any]:
        """执行一次被观察的节点，并在入口检查停止哨兵。"""

        if journal is not None and name not in _STOP_EXEMPT_NODES and journal.stop_requested():
            journal.emit(
                "guard.stop", node=name, branch=branch, status="stopped",
                reason="stop_requested",
            )
            return {
                "stage": "stopped",
                "status": "stopped",
                "reason": "stop_requested",
                "terminal": "stopped",
            }
        attempt = state.get("conversation_attempts")
        if journal is not None:
            journal.emit("node.start", node=name, branch=branch, attempt=attempt)
        started = time.monotonic()
        try:
            result = func(state)
        except Exception:
            if journal is not None:
                journal.emit(
                    "node.end", node=name, branch=branch, attempt=attempt,
                    status="error",
                    duration_ms=round((time.monotonic() - started) * 1000.0, 3),
                )
            raise
        if result.get("terminal") == "paused":
            status = "pause"
        elif result.get("terminal") == "stopped":
            status = "stopped"
        elif result.get("recover_stage"):
            status = "recover"
        else:
            status = "ok"
        if journal is not None:
            journal.emit(
                "node.end", node=name, branch=branch, attempt=attempt, status=status,
                duration_ms=round((time.monotonic() - started) * 1000.0, 3),
            )
        return result

    return wrapped


def _recast(frame: Any, role: str, caption: str) -> Any:
    """把同一帧证据换到另一阶段角色，避免重复采集同一页面。"""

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


# 聊天顶部三入口的中文标签；用于确认复用帧的 XML 仍包含可审核的入口控件。
def _toolbar_signature(xml: str) -> tuple[bytes, ...]:
    """提取顶部入口的按钮子树，随位置、可点击性及同按钮状态控件的变化而变化。"""

    root = ET.fromstring(xml)
    parents = {child: parent for parent in root.iter() for child in parent}
    buttons = []
    for node in root.iter():
        if node.get("resource-id", "").rsplit("/", 1)[-1].lower() != "mtextview":
            continue
        if not any(node.get(key) in SHORTCUT_LABELS.values() for key in ("text", "content-desc")):
            continue
        button = parents.get(node, node)
        buttons.append(ET.tostring(button, encoding="utf-8"))
    return tuple(buttons)


def _same_frame_size(dimensions: tuple[int, int], size: Any) -> bool:
    """比较截图像素尺寸与设备当前屏幕尺寸，任一方向相反同样视为不一致。"""

    return dimensions == (size.width, size.height)


class _UnreadGraphNodes:
    """绑定同一根 operation、持久断点和注入依赖的同步图节点。"""

    def __init__(self, runtime: _UnreadRuntime) -> None:
        self.r = runtime

    # ---- 共享 helper -------------------------------------------------
    def _counts(self) -> dict[str, int]:
        """返回当前运行计数的快照，避免图状态直接引用可变字典。"""

        return dict(self.r.counts)

    def _update_checkpoint(self, stage: str, **fields: Any) -> None:
        """在阶段变化后写入脱敏断点，不复制聊天正文或证据内容。"""

        self.r.checkpoint.update(stage, **fields)

    def _bump(self, key: str, amount: int = 1) -> None:
        """累加一个可能不在初始计数键内的运行计数，避免 KeyError 中断图。"""

        self.r.counts[key] = self.r.counts.get(key, 0) + amount

    def _bump_locked(self, key: str, amount: int = 1) -> None:
        """线程安全地累加视觉计数；并行只读分支在工作线程中也会调用。"""

        lock = getattr(self.r, "scratch_lock", None)
        if lock is None:
            self.r.counts[key] = self.r.counts.get(key, 0) + amount
            return
        with lock:
            self.r.counts[key] = self.r.counts.get(key, 0) + amount

    def _visual_mode(self) -> str:
        """返回本次运行的视觉审核策略；缺省按 fallback 处理，兼容无该字段的旧替身。"""

        return str(getattr(self.r.settings, "visual_review_mode", "fallback") or "fallback")

    def _visual_skip(self, *, determinate: bool) -> bool:
        """判断是否跳过本次视觉审核，并记录脱敏计数。

        ``fallback`` 下结构证据已能给出确定结论时跳过模型（计入 ``visual_review_skipped``），
        结构未知/歧义时回退到模型（计入 ``visual_review_fallback``）；``always`` 一律调用。
        """

        if self._visual_mode() == "always":
            return False
        if determinate:
            self._bump_locked("visual_review_skipped")
            return True
        self._bump_locked("visual_review_fallback")
        return False

    def _mark_partial(self, reason: str) -> None:
        """只要没有暂停，就把未覆盖/未授权等结束原因记为 partial。"""

        if self.r.counts.get("_status") != "paused":
            self.r.counts["_status"] = "partial"
            self.r.counts["_reason_text"] = reason

    def _set_pause(self, reason: str, page: str | None = None) -> None:
        """记录暂停终态原因；后续收尾保留根 operation 供重启复用。"""

        self.r.counts["_status"] = "paused"
        self.r.counts["_reason_text"] = reason
        if page:
            self.r.counts["_page"] = page

    # ---- 入口与前台 ---------------------------------------------------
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
            return self._request_device_recovery(state, "identify_page", "messages", error)
        except Exception:
            return {"stage": "identify_page", **_pause(state, "page_identify_unavailable")}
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

    # ---- 新批次入口 ---------------------------------------------------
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
                listing = _read_message_list(
                    self.r.ctx, self.r.actions, self.r.recovery, self.r.ui_recovery,
                    include_screenshot=False,
                )
        except _UnreadWorkflowPause as error:
            return {"stage": "open_messages", **_pause(state, error.reason, error.page.value)}
        except BossActionError as error:
            if error.page is not None and error.page.kind == PageKind.DIALOG:
                return self._request_recovery(state, "open_messages", "messages", error.reason)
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
        if not isinstance(before, ListPage):
            before = None
        original = state.get("original_filter_active")
        if state.get("filter_control_absent") and not state.get("filter_touched") and original is not True:
            updated = {"stage": "list_ready"}
        elif original is None:
            updated = {"stage": "apply_filter", **_pause(state, "filter_state_unavailable", "messages")}
        elif original is True:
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
        return {**updated, "filter_listing_handle": None, "abandon_reason": None}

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

    # ---- 列表循环 -----------------------------------------------------
    def scan_list(self, state: UnreadGraphState) -> dict[str, Any]:
        """读取当前列表并挑选下一个明确未读 HR；无候选时按边界滚动。"""

        if (
            self.r.max_conversations is not None
            and int(state.get("conversation_attempts") or 0) >= self.r.max_conversations
        ):
            self._mark_partial("conversation_limit_reached")
            return {"stage": "conversation_limit", "candidate": None}
        # 后续扫描可能滚动或改变筛选，不能把上次返回列表的旧证据用于收尾。
        self.r.drop_scratch(state.get("filter_listing_handle"))
        listing = None
        if state.get("stage") in {"filter_applied", "list_ready"}:
            # 刚应用筛选：消费动作已确认或审核期间读到的列表，避免重复读取。
            take = getattr(self.r, "take_prefetched_listing", None)
            listing = take() if callable(take) else None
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
                return self._request_device_recovery(state, "scan_list", "messages", error)
            except records.RecordError as error:
                return {"stage": "scan_list", **_pause(state, error.reason)}

        manual_scan = state.get("filter_control_absent", False)
        if manual_scan and "filter_control_absent" not in listing.status_evidence:
            return {"stage": "filter_reappeared", "filter_control_absent": False,
                    "original_filter_active": listing.filter_active, "candidate": None,
                    "seen_viewports": []}
        handled = set(state.get("handled") or [])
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
                    row.kind == ConversationKind.HR and row.unread is True
                    and self._already_answered(row.ref)
                ):
                    self.r.counts["already_answered_skipped"] += 1
        candidate = next(
            (
                row for row in listing.items
                if row.kind == ConversationKind.HR and row.unread is True
                and _identity_key(row.ref) not in handled
                and not self._already_answered(row.ref)
            ),
            None,
        )
        update: dict[str, Any] = {
            "stage": "list_scanned",
            "observed_rows": sorted(observed),
            "page_kind": PageKind.MESSAGES.value,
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
            return update
        update["candidate"] = None
        direction = state.get("scan_direction", "down")
        boundary = listing.top_reached if direction == "up" else listing.bottom_reached
        if boundary is True:
            if manual_scan and direction == "down" and not listing.top_reached:
                return {**update, "scan_direction": "up", "seen_viewports": []}
            update["stage"] = "list_exhausted"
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
        """逐屏查找未读；无筛选入口且下滑无进展时，再查起始视口上方。"""

        try:
            listing = self.r.actions.scroll_conversations(
                state.get("scan_direction", "down"), timeout_s=_timeout(self.r.ctx)
            )
        except BossActionError as error:
            return {"stage": "scroll_list", **_pause(state, error.reason, error.page.kind.value if error.page else "messages")}
        if listing.changed is not True:
            if state.get("filter_control_absent") and state.get("scan_direction", "down") == "down":
                return {"stage": "list_scrolled", "scan_direction": "up", "seen_viewports": []}
            self._mark_partial("list_scroll_no_progress")
            return {"stage": "list_scroll_no_progress", "coverage_unproven": True}
        return {"stage": "list_scrolled"}

    # ---- 打开与采集 ---------------------------------------------------
    def _review_open(
        self, state: UnreadGraphState, ref: ConversationRef,
        conversation_key: str | None, stage: str,
    ) -> dict[str, Any] | None:
        """打开会话后、采集前审核目标身份；不通过不读取历史也不写业务事实。"""

        if not conversation_key:
            return {"stage": stage, **_pause(state, "conversation_identity_unavailable", "chat")}
        frame = self._capture(state, "chat_open", "current", "打开会话后")
        if frame is None:
            return {"stage": stage, **_pause(state, "visual_frame_unavailable", "chat")}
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
            return {"stage": stage, **_pause(state, "chat_open_visual_invalid", "chat")}
        if opened.route == "recover":
            return self._request_recovery(state, stage, "chat", "visual_blocking_dialog")
        if opened.route != "proceed":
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
            return {"stage": stage}
        frame = self._capture(state, "capture", "current", "采集上下文")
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
            pending_send = self._latest(REPLY_SEND_TYPE, pending_target)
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
            return error.result
        except BossActionError as error:
            if error.page is not None and error.page.kind == PageKind.DIALOG:
                return self._request_recovery(state, "resume_pending", "chat", error.reason)
            return {"stage": "resume_pending", **_pause(state, error.reason, error.page.kind.value if error.page else None)}
        except _UnreadWorkflowPause as error:
            return {"stage": "resume_pending", **_pause(state, error.reason, error.page.value)}
        except records.RecordError as error:
            return {"stage": "resume_pending", **_pause(state, error.reason)}
        capture_result = capture.get("result")
        target_key = capture.get("target_message_key") or state.get("target_message_key")
        if capture_result == "already_answered" and isinstance(target_key, str):
            pending_send = self._latest(REPLY_SEND_TYPE, target_key)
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

        payload = state.get("candidate")
        if not isinstance(payload, dict):
            return {"stage": "open_capture", **_pause(state, "candidate_identity_unavailable", "messages")}
        try:
            row = _summary_from_payload(payload)
        except records.RecordError as error:
            return {"stage": "open_capture", **_pause(state, error.reason, "messages")}
        self.r.ui_recovery.begin_target(row.ref)
        try:
            opened = begin_capture_unread(
                self.r.ctx, self.r.actions, row, recovery=self.r.ui_recovery,
                allow_read=bool(state.get("target_conversation")),
                include_history=not bool(state.get("target_conversation")),
            )
        except BossActionError as error:
            if error.page is not None and error.page.kind == PageKind.DIALOG:
                return self._request_recovery(state, "open_capture", "chat", error.reason)
            if (state.get("target_conversation")
                    and error.reason in {"unsupported_page", "invalid_page"}):
                return {"stage": "open_capture", **_pause(
                    state, error.reason, error.page.kind.value if error.page else None,
                )}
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
        try:
            prepared = prepare_capture(opened)
        except BossActionError as error:
            if error.page is not None and error.page.kind == PageKind.DIALOG:
                return self._request_recovery(state, "open_capture", "chat", error.reason)
            return self._request_device_recovery(
                state, "open_capture", error.page.kind.value if error.page else "messages", error,
            )
        except _UnreadWorkflowPause as error:
            return {"stage": "open_capture", **_pause(state, error.reason, error.page.value)}
        except records.RecordError as error:
            return {"stage": "open_capture", **_pause(state, error.reason)}
        capture = prepared["capture"]
        frame = self._capture(state, "capture", "current", "采集上下文")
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
            "capture_frame_ref": frame.reference,
            "capture_review_result": None,
            "hr_decision_result": None,
            "top_entry_result": None,
            "top_entry_confirmed": False,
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

    # ---- 只读审核与串行持久化 -----------------------------------------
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
        return {"hr_decision_result": self._decision_result(owner, capture, ref)}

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
        if self.r.journal is not None:
            self.r.journal.emit(
                "merge", node="merge_conversation_results", status=status,
                wait_ms=wait_ms,
                duration_ms=round((time.monotonic() - started) * 1000.0, 3),
            )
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
            # 采集结果本身不可判断：不启动模型，持久化后按现状以 needs_review 收尾。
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
        return {**cleared, "stage": "target_captured"}

    # ---- 语义判断 -----------------------------------------------------
    def _decision_prefetch(
        self, owner: RunContext, capture: dict[str, Any],
    ) -> dict[str, Any]:
        """串行预取 HR 意图判断所需的数据库事实，供并行只读分支使用。

        业务库连接为默认 ``check_same_thread=True``，并行分支在工作线程中不得
        读取；因此 ``hr_reply_state`` 与 ``previous_hr_decision`` 只在串行节点
        取值放入本进程结果存储，``infer_hr_intent`` 只用这些事实计算。
        """

        keys = capture.get("inbound_keys") or []
        if capture.get("result") != "performed" or not keys or not capture.get("conversation_key"):
            return {"message_key": None, "reply_state": None, "previous": None}
        message_key = keys[-1]
        try:
            return {
                "message_key": message_key,
                "reply_state": records.hr_reply_state(owner.connection, message_key),
                "previous": records.previous_hr_decision(owner.connection, message_key),
            }
        except records.RecordError as error:
            return {"error": error.reason}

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
            context_digest = hashlib.sha256(json.dumps(model_context, sort_keys=True).encode()).hexdigest()
            prior_params = (previous or {}).get("payload", {}).get("parameters", {})
            if prior_params.get("context_digest") != context_digest:
                view = _capture_view(capture, ref)
                parameters, decision_text = _model_result(
                    view, self.r.profile, self.r.settings, message_key,
                    _disclosure_status(capture, self.r.profile),
                    transport=self.r.transport, prompt_dir=self.r.prompt_dir,
                    decision_adapter=self.r.decision_adapter,
                    observer=self.r.journal,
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
                    **( {} if self.r.journal is None else {"observer": self.r.journal} ),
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

    # ---- 顶部三项动作 -------------------------------------------------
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
            return {"stage": f"{kind}_action", f"{kind}_state": "unknown", **_pause(
                state, "top_entries_not_confirmed", "chat")}
        joint = self._fresh_joint_entry(state, kind, conversation_key)
        if joint is not None:
            applied = self._apply_joint_entry(state, ref, conversation_key, kind, joint)
            if applied is not None:
                return applied
            # 联合审核已有结论但该入口证据失效：保持现场，不降级为单入口审核。
            self._bump(f"{kind}_joint_hold")
            return {"stage": f"{kind}_action", f"{kind}_state": "unknown", **_pause(
                state, "top_entries_not_confirmed", "chat")}
        if kind == "resume":
            return self._run_resume(state, ref, conversation_key)
        return self._run_exchange(state, ref, conversation_key, kind)

    def _read_structural_top_entry(
        self, state: UnreadGraphState, ref: ConversationRef, kind: str,
    ) -> str:
        """从当前聊天页最新 XML 唯一分类入口；结构不完整时交回视觉审核。"""

        try:
            current = self.r.actions.read_conversation(
                expected_ref=ref, timeout_s=_timeout(self.r.ctx))
            if current.ref != ref:
                return "unknown"
            xml = self.r.actions.device.dump_ui(timeout_s=_timeout(self.r.ctx))
            labels = classify_top_entry_labels(xml)
            if not all(value != "unknown" for value in labels.values()):
                return "unknown"
            status = labels.get(kind, "unknown")
            if kind == "resume" and status == "executable" and resume_already_sent(xml):
                return "done"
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

    def _reserve(
        self, action_type: str, conversation_key: str, ref: ConversationRef,
        *, subject_type: str = "conversation", subject_key: str | None = None,
    ) -> records.GraphActionLease:
        """原子预留一个具体动作步骤；活跃持有者只返回无执行权。"""

        return records.reserve_graph_action(
            self.r.ctx,
            workflow_id=UNREAD_GRAPH_WORKFLOW_ID,
            action_type=action_type,
            subject_type=subject_type,
            subject_key=subject_key or conversation_key,
            payload={"target": dict(target_payload(ref) or {}), "page_kind": "chat"},
        )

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
            observer=self.r.journal,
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

    # ---- 顶部三入口联合审核 -------------------------------------------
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
        if not state.get("top_authorized") or state.get("capture_result") != "performed":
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
                observer=self.r.journal,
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
                observer=self.r.journal,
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
            return {"stage": "top_entries_confirm", **_pause(
                state, "top_entry_confirm_unavailable", "chat")}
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
                    prompt_dir=self.r.prompt_dir, observer=self.r.journal,
                    model=None,
                )
            except Exception:
                review = None
            if review is not None and len(review.entries) == 3 and all(
                    entry.action == "skip" for entry in review.entries):
                return {"stage": "top_entries_confirm", "top_entry_confirmed": True}
        return {"stage": "top_entries_confirm", **_pause(
            state, "top_entry_confirm_unavailable", "chat")}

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

    # ---- 发简历 -------------------------------------------------------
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
        try:
            tapped = self.r.actions.tap_chat_shortcut("resume", timeout_s=_timeout(self.r.ctx))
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
                return {"stage": "resume_action", "resume_state": "unknown", **_pause(state, "resume_unknown", "chat")}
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
                confirmed = self.r.actions.confirm_chat_shortcut("resume", timeout_s=_timeout(self.r.ctx))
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
            return {"stage": "resume_action", "resume_state": "unknown", **_pause(state, "resume_unknown", "chat")}
        status = classify_top_entry_labels(after.ui_xml or "").get("resume", "unknown")
        result = "performed" if (
            status in {"requested", "done"}
            or resume_already_sent(after.ui_xml or "")
        ) else "unknown"
        if not self._record_graph(
            lease, result, conversation_key,
            {"action": "resume", "stage": "after", "status": status,
             "observed_page": after.page.kind.value},
            observed=False,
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
            return {"stage": "resume_action", "resume_state": "unknown", **_pause(state, "resume_unknown", "chat")}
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
        return {"stage": "resume_action", "resume_state": "unknown", **_pause(state, "resume_unknown", "chat")}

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

    # ---- 换微信 / 换电话 ---------------------------------------------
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
            return {"stage": f"{kind}_action", f"{kind}_state": "unknown", **_pause(state, f"{kind}_unknown", "chat")}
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
        try:
            tapped = self.r.actions.tap_chat_shortcut(kind, timeout_s=_timeout(self.r.ctx))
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
                return {"stage": f"{kind}_action", f"{kind}_state": "unknown", **_pause(state, f"{kind}_unknown", "chat")}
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
            return {"stage": f"{kind}_action", f"{kind}_state": "unknown", **_pause(state, f"{kind}_unknown", "chat")}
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
                    return {"stage": f"{kind}_action", f"{kind}_state": "unknown", **_pause(state, f"{kind}_unknown", "chat")}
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
                return {"stage": f"{kind}_action", f"{kind}_state": "unknown", **_pause(state, f"{kind}_unknown", "chat")}
        if action_frame.page.kind == PageKind.DIALOG:
            if not self._record_graph(lease, "performed", conversation_key, {"action": kind, "step": "entry", "taps": taps, "observed": "dialog"}, observed=True):
                return {"stage": f"{kind}_action", **_pause(state, "graph_action_record_failed", "chat")}
            return self._confirm_exchange(state, conversation_key, kind, lease, None, action_frame)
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
            confirmed = self.r.actions.confirm_chat_shortcut(kind, timeout_s=_timeout(self.r.ctx))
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
                return {"stage": f"{kind}_action", f"{kind}_state": "unknown", **_pause(state, f"{kind}_unknown", "chat")}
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
            return {"stage": f"{kind}_action", f"{kind}_state": "unknown", **_pause(state, f"{kind}_unknown", "chat")}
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
            return {"stage": f"{kind}_action", f"{kind}_state": "unknown", **_pause(state, f"{kind}_unknown", "chat")}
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
        return {"stage": f"{kind}_action", f"{kind}_state": "unknown", **_pause(state, f"{kind}_unknown", "chat")}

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
            return {"stage": f"{kind}_action", f"{kind}_state": "unknown", **_pause(state, f"{kind}_unknown", "chat")}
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

    # ---- 回复与收尾 ---------------------------------------------------
    @_timed("reply")
    def reply(self, state: UnreadGraphState) -> dict[str, Any]:
        """按本次采集与草稿发送；用户接受忽略顶部动作期间的新消息。"""

        owner = self.r.owner_ctx(state)
        ref = _ref_from_state(state)
        target_key = state.get("target_message_key")
        conversation_key = state.get("conversation_key")
        if ref is None or not target_key or not conversation_key:
            return {"stage": "reply", **_pause(state, "conversation_identity_unavailable", "chat")}
        early_send = self._latest(REPLY_SEND_TYPE, target_key)
        needs_reconcile = False
        if early_send is not None and early_send.state == "performed":
            recorded_reply = records.latest_hr_reply(owner.connection, target_key)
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
            confirmation = _confirmation_reply_text(
                ATTACHMENT_CONTACT_CONFIRMATION, owner.connection,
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
        try:
            reply_decision_id, reserved = records.reserve_hr_reply(
                owner, target_key, int(previous["id"])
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

        input_lease = self._latest(REPLY_INPUT_TYPE, target_key)
        send_lease = self._latest(REPLY_SEND_TYPE, target_key)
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
            input_lease = self._latest(REPLY_INPUT_TYPE, target_key)

        if input_lease is None:
            try:
                input_lease = self._reserve(
                    REPLY_INPUT_TYPE, target_key, ref,
                    subject_type="message", subject_key=target_key,
                )
            except records.RecordError as error:
                return {"stage": "reply", **_pause(state, error.reason, "chat")}
            if input_lease.state == "performed":
                pass
            elif input_lease.hold is None and input_lease.state == "reserved":
                return {"stage": "reply", **_pause(state, "reservation_active", "chat")}
            else:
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
            send_result = self.r.actions.send_text(
                ref, reply_text,
                keyboard_package=self.r.keyboard_package,
                timeout_s=_timeout(self.r.ctx),
                resume_verified_draft=resume_existing,
                before_send=before_send,
                # 不再重读上下文，发送动作仍核验目标聊天身份。
                verify_identity=True,
                on_input_verified=input_verified,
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
                return {"stage": "reply", "reply_state": "unknown", **_pause(state, "reply_unknown", "chat")}
            self._mark_partial("reply_not_performed")
            return {
                "stage": "reply", "reply_state": "not_performed",
                "pending_finish_result": "not_performed",
            }

        if send_result.status == "performed" and send_result.new_outbound_messages == 1:
            # B2 已确认唯一新增出站且整段正文一致，属结构确定的 performed 证据：
            # fallback 下跳过发送后视觉，直接记为已发送；always 仍做 send_check。
            if self._visual_skip(determinate=True):
                return self._record_reply_sent(
                    state, owner, target_key, conversation_key, reply_text, mode,
                    reply_decision_id, send_lease,
                    frame_ref=(
                        hook["before"].reference if hook.get("before") is not None else None
                    ),
                )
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
            return self._record_reply_sent(
                state, owner, target_key, conversation_key, reply_text, mode,
                reply_decision_id, send_lease,
                frame_ref=(
                    hook["before"].reference if hook.get("before") is not None else None
                ),
            )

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
        return {"stage": "reply", "reply_state": "unknown", **_pause(state, "reply_unknown", "chat")}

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
        outbound = _outbound_record(owner, conversation_key, target_key, reply_text)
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
            return {"stage": "reply", "reply_state": "unknown", **_pause(state, "reply_unknown", "chat")}
        if fresh.ref is None or fresh.ref.identity_ambiguous:
            return {"stage": "reply", "reply_state": "unknown", **_pause(state, "reply_unknown", "chat")}
        for expected, actual in (
            (ref.contact, fresh.ref.contact),
            (ref.company, fresh.ref.company),
        ):
            if expected is not None and expected != actual:
                return {"stage": "reply", "reply_state": "unknown", **_pause(state, "reply_unknown", "chat")}
        visible = [m for m in fresh.messages if m.direction.value != "system"]
        if not visible or visible[-1].direction.value != "outbound":
            return {"stage": "reply", "reply_state": "unknown", **_pause(state, "reply_unknown", "chat")}
        if (visible[-1].content or "").strip() != reply_text.strip():
            return {"stage": "reply", "reply_state": "unknown", **_pause(state, "reply_unknown", "chat")}
        # 目标入站必须仍在本次可见上下文中，且不能把旧同文出站当作新增证据。
        visible_keys = {
            key for key in (
                message_key_for(ref, conversation_key, message) for message in visible
            ) if key
        }
        if target_key not in visible_keys:
            return {"stage": "reply", "reply_state": "unknown", **_pause(state, "reply_unknown", "chat")}
        capture = records.load_hr_capture(owner.connection, state.get("capture_key") or "")
        if capture is None:
            return {"stage": "reply", "reply_state": "unknown", **_pause(state, "reply_unknown", "chat")}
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
            return {"stage": "reply", "reply_state": "unknown", **_pause(state, "reply_unknown", "chat")}
        try:
            before_ref = records.graph_action_frame_reference(
                owner.connection, send_lease.decision_id
            )
        except records.RecordError:
            before_ref = None
        after = self._capture(state, "reply", "after", "回复发送结果核对")
        if not isinstance(before_ref, str) or after is None:
            return {"stage": "reply", "reply_state": "unknown", **_pause(state, "reply_unknown", "chat")}
        try:
            before = self.r.visual.load_frame(
                before_ref, role="before", caption="回复输入后",
                expected_package=self.r.actions.boss_package,
            )
        except (OSError, records.RecordError):
            return {"stage": "reply", "reply_state": "unknown", **_pause(state, "reply_unknown", "chat")}
        if self._visual_mode() != "always":
            # 兜底恢复分支失去 B2 的实时 performed 证据，即使 fallback 也保留视觉核对。
            self._bump_locked("visual_review_fallback")
        review = self._review(
            review_point="unread_reply", stage="send_check",
            frames=[before, after], target=ref, label=f"reply_send_observe:{target_key}",
        )
        if review.route != "proceed":
            return {"stage": "reply", "reply_state": "unknown", **_pause(state, "reply_unknown", "chat")}
        self.r.counts["reply_send_reconciled"] += 1
        return self._record_reply_sent(
            state, owner, target_key, conversation_key, reply_text, mode,
            reply_decision_id, send_lease, frame_ref=before_ref,
        )

    def finish_conversation(self, state: UnreadGraphState) -> dict[str, Any]:
        """按本次会话结果收尾 discovery；未授权回复保留 pending 供后续授权。"""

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
            elif result in {"already_answered", "needs_review"}:
                records.finish_unread_discovery(owner, decision_id, result, capture=capture)
            else:
                records.finish_unread_discovery(owner, decision_id, result, capture=capture)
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

    # ---- 明确拒绝后的手机端删除 ---------------------------------------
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
    ) -> bool:
        """写一条 rejected_delete 审计；失败时设置暂停并返回 False，停止后续删除。"""

        try:
            records.save_rejected_delete(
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
            page = self.r.actions.return_to("messages", timeout_s=_timeout(self.r.ctx))
            if page.kind != PageKind.MESSAGES:
                return self._rejected_delete_skipped(
                    state, owner, conversation_key, "page_not_messages")
            listing = _read_message_list(
                self.r.ctx, self.r.actions, self.r.recovery, self.r.ui_recovery,
                include_screenshot=False,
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

        first = self._call_rejected_delete(ref, listing)
        if first["status"] == "performed":
            if not self._record_rejected_delete(
                owner, conversation_key, "performed", authorized=True,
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
            if not self._record_rejected_delete(
                owner, conversation_key, "unknown", authorized=True,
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
            return {"stage": "rejected_delete", **_pause(
                state, "rejected_delete_unknown", "messages")}
        # not_performed 且确定无副作用：先记一次审计，再做一次有界恢复。
        evidence_ref = self._save_rejected_delete_evidence(
            "rejected_delete_not_performed")
        if not self._record_rejected_delete(
            owner, conversation_key, "not_performed", authorized=True,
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
        second = self._call_rejected_delete(ref, retry_listing)
        if second["status"] == "performed":
            if not self._record_rejected_delete(
                owner, conversation_key, "performed", authorized=True,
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
        if not self._record_rejected_delete(
            owner, conversation_key, result, authorized=True,
            attempt=2, device_operation_id=second.get("device_operation_id"),
            evidence_ref=evidence_ref2 or evidence_ref, reason=second.get("reason"),
        ):
            return {"stage": "rejected_delete", **_pause(
                state, "rejected_delete_audit_failed", "chat")}
        self._bump(
            "rejected_delete_unknown" if result == "unknown"
            else "rejected_delete_not_performed"
        )
        return {"stage": "rejected_delete", **_pause(
            state, "rejected_delete_unknown" if result == "unknown"
            else "rejected_delete_not_performed", "messages")}

    def return_list(self, state: UnreadGraphState) -> dict[str, Any]:
        """返回列表只读结构，把本次视口暂存供紧邻的筛选恢复复用。"""

        self.r.drop_scratch(state.get("filter_listing_handle"))
        try:
            page = self.r.actions.return_to("messages", timeout_s=_timeout(self.r.ctx))
            if page.kind != PageKind.MESSAGES:
                return {"stage": "return_list", **_pause(state, "return_to_messages_unconfirmed", page.kind.value)}
            listing = _read_message_list(
                self.r.ctx, self.r.actions, self.r.recovery, self.r.ui_recovery,
                include_screenshot=False,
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
        if (
            self.r.max_conversations is not None
            and int(state.get("conversation_attempts") or 0) >= self.r.max_conversations
        ):
            # 达到会话上限也必须先回到列表再恢复筛选。
            self._mark_partial("conversation_limit_reached")
            return {
                "stage": "conversation_limit",
                "page_kind": PageKind.MESSAGES.value,
                "current_filter_active": listing.filter_active,
                "final_page": PageKind.MESSAGES.value,
                "candidate": None,
                "filter_listing_handle": handle,
            }
        return {
            "stage": "messages_ready",
            "page_kind": PageKind.MESSAGES.value,
            "current_filter_active": listing.filter_active,
            "final_page": PageKind.MESSAGES.value,
            "candidate": None,
            "filter_listing_handle": handle,
        }

    def restore_filter(self, state: UnreadGraphState) -> dict[str, Any]:
        """优先复用拒绝跳过列表恢复筛选，清理两类句柄；失败仍暂停。"""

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
            self.r.counts["filter_restored"] += 1
            self._update_checkpoint(
                "filter_restored",
                original_filter_active=original,
                current_filter_active=False,
                filter_touched=False,
                last_confirmed_action="restore_conversation_filter",
            )
            return {"stage": "filter_restored", "filter_touched": False, "current_filter_active": False,
                    **cleared}
        if original is True:
            self.r.recovery["filter_restore"] = {"status": "preserved", "reason": None}
        return {"stage": "filter_restored", **cleared}

    # ---- 异常恢复 -----------------------------------------------------
    def _request_recovery(
        self, state: UnreadGraphState, target_stage: str, expected: str, reason: str,
    ) -> dict[str, Any]:
        """登记一次图内恢复请求；恢复成功后回到原业务节点。"""

        self.r.counts["recovery_events"] += 1
        if self.r.journal is not None:
            self.r.journal.emit("recover.request", stage=target_stage, reason=reason)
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

    # ---- 收尾 ---------------------------------------------------------
    def finalize(self, state: UnreadGraphState) -> dict[str, Any]:
        """由图生成批次终态并只在 completed/partial/failed 时关闭 operation。"""

        status = state.get("status") or "completed"
        reason = state.get("reason")
        if status == "stopped":
            # 人工停止：不关闭操作也不解析断点，保留可续接现场。
            self._update_checkpoint(
                "workflow_stopped",
                pause_reason=reason or "stop_requested",
                original_filter_active=state.get("original_filter_active"),
                current_filter_active=state.get("current_filter_active"),
                filter_touched=state.get("filter_touched"),
            )
            return {
                "stage": "finalized",
                "finished": True,
                "status": "stopped",
                "reason": reason or "stop_requested",
                "terminal": "stopped",
                "action_counts": records.graph_action_counts(
                    self.r.ctx.connection, self.r.ctx.operation_id
                ),
                "counts": self._counts(),
            }
        if status != "paused" and self.r.counts.get("_status") == "partial":
            status = "partial"
            reason = reason or self.r.counts.get("_reason_text")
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
        if status in {"completed", "partial", "failed"}:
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


# ---- 条件路由 ---------------------------------------------------------


def _route_after_admission(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    return "finalize" if state.get("terminal") else "read_foreground"


def _route_after_foreground(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    if state.get("terminal"):
        return "finalize"
    return {"boss": "identify_page", "other": "switch_app"}.get(
        str(state.get("foreground")), "finalize"
    )


def _route_after_switch(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    if state.get("terminal"):
        return "finalize"
    return "identify_page" if state.get("foreground") == "boss" else "finalize"


def _route_after_identify(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    if state.get("terminal"):
        return "finalize"
    if state.get("target_conversation"):
        return "load_target"
    if state.get("page_kind") == "dialog" and state.get("surface_action"):
        return {
            "resume": "resume_action",
            "wechat": "wechat_action",
            "phone": "phone_action",
        }[str(state["surface_action"])]
    if state.get("entry_mode") == "resume" and state.get("page_kind") == "chat":
        return "resume_pending"
    return "open_messages"


def _route_after_messages(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    if state.get("terminal"):
        return "finalize"
    if state.get("entry_mode") == "resume":
        if state.get("original_filter_active") is False and state.get("filter_touched"):
            return "restore_pending_filter"
        return "resume_pending"
    return "apply_filter"


def _route_after_filter(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    if state.get("terminal"):
        return "finalize"
    if state.get("entry_mode") == "resume" and isinstance(
        state.get("pending_decision_id"), int
    ):
        return "resume_pending"
    return "scan_list"


def _route_after_scan(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    if state.get("terminal"):
        return "finalize"
    if state.get("stage") == "filter_reappeared":
        return "apply_filter"
    if isinstance(state.get("candidate"), dict):
        return "open_capture"
    if state.get("coverage_unproven"):
        return "restore_filter"
    if state.get("stage") in {"list_exhausted", "conversation_limit"}:
        return "restore_filter"
    if state.get("stage") == "list_coverage_unproven":
        return "restore_filter"
    return "scroll_list"


def _route_after_scroll(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    if state.get("terminal"):
        return "finalize"
    if state.get("coverage_unproven"):
        return "restore_filter"
    return "scan_list"


def _route_after_capture(state: UnreadGraphState) -> str | list[str]:
    """条件边路由：采集完成后同一 superstep 并行启动只读分支。

    上下文审核、HR 意图推理与顶部入口联合审核三条只读分支并行；顶部入口分支在
    未授权或采集不可判定时为零动作跳过，故始终纳入扇出以保证静态汇合边可满足。
    """

    if state.get("terminal"):
        return "finalize"
    if state.get("recover_stage"):
        return "recover"
    result = state.get("capture_result")
    if result in {"performed", "needs_review"}:
        # 阶段 B：上下文视觉审核、HR 意图推理与顶部入口联合审核同一 superstep 并行只读，
        # 汇合后再由串行节点统一写业务事实；含仅需部分快照的 needs_review。
        return ["review_context_frame", "infer_hr_intent", "review_top_entries_parallel"]
    if result == "reply_reconcile":
        return "reply"
    if result == "already_answered":
        return "finish_conversation"
    return "finalize"


def _route_after_resume_capture(state: UnreadGraphState) -> str:
    """条件边路由：旧 pending 续接路径仍直接进入语义判断节点。"""

    if state.get("terminal"):
        return "finalize"
    if state.get("stage") == "resume_abandoned":
        # 旧目标已无法唯一定位：放弃该发现后回到全新扫描入口。
        return "open_messages"
    if state.get("recover_stage"):
        return "recover"
    result = state.get("capture_result")
    if result == "performed":
        return "decide"
    if result == "reply_reconcile":
        return "reply"
    if result == "already_answered":
        return "finish_conversation"
    return "finalize"


def _route_after_merge(state: UnreadGraphState) -> str:
    """条件边路由：汇合校验后进入串行持久化，或按暂停原因收尾。"""

    if state.get("terminal"):
        return "finalize"
    if state.get("recover_stage"):
        return "recover"
    if state.get("stage") == "merge_recompute":
        # 分支在无业务库句柄的工作线程中运行：回主线程按已存快照串行补算。
        return "infer_hr_intent_serial"
    if state.get("stage") == "merge_audit_capture":
        # 采集审核失败：先由串行节点落定向审计记录，再按原原因暂停。
        return "audit_capture_failure"
    return "persist_conversation_results"


def _route_after_serial_intent(state: UnreadGraphState) -> str:
    """条件边路由：串行补算 HR 意图后回汇合节点复检。"""

    if state.get("terminal"):
        return "finalize"
    if state.get("recover_stage"):
        return "recover"
    return "merge_conversation_results"


def _route_after_persist(state: UnreadGraphState) -> str:
    """条件边路由：串行持久化后按已保存的决定推进业务顺序。"""

    if state.get("terminal"):
        return "finalize"
    if state.get("recover_stage"):
        return "recover"
    if state.get("stage") == "target_captured":
        # 采集结果本身不可判断：与现状一致，保留 pending 发现并收尾。
        return "finalize"
    return _route_after_decide(state)


def _route_after_decide(state: UnreadGraphState) -> str:
    """条件边路由：决定保存后先做一次顶部联合审核，再由三个串行动作消费。

    ``skip_top_actions`` 为真时（例如岗位薪资区间上限低于本机底线）直接进入文本
    回复，即便三入口全部授权也不进入联合审核或任何顶部动作节点。
    """
    if state.get("terminal"):
        return "finalize"
    if state.get("recover_stage"):
        return "recover"
    if not state.get("decision_saved"):
        return "finish_conversation"
    if state.get("intent") == "rejected":
        # 明确拒绝：进入独立的手机端删除分支；未授权时该分支回落到原拒绝路径。
        return "rejected_delete"
    if state.get("skip_top_actions"):
        return "reply"
    return "review_top_entries"


def _route_after_rejected_delete(state: UnreadGraphState) -> str:
    """条件边路由：拒绝删除后按结果进入恢复、继续扫描或原拒绝回复路径。"""
    if state.get("terminal"):
        return "finalize"
    if state.get("recover_stage"):
        return "recover"
    if state.get("rejected_delete_continue"):
        if state.get("target_conversation"):
            return "finalize"
        return "scan_list"
    return "reply"


def _route_after_top_entries(state: UnreadGraphState) -> str:
    """条件边路由：联合审核后进入首个顶部动作；审核失败已暂停则直接收尾。"""
    if state.get("terminal"):
        return "finalize"
    if state.get("recover_stage"):
        return "recover"
    return "resume_action"


def _route_after_action(state: UnreadGraphState, kind: str) -> str:
    """条件边路由：顶部动作后按顺序进入下一动作或回复。"""
    if state.get("terminal"):
        return "finalize"
    if state.get("recover_stage"):
        return "recover"
    if kind == "phone" and state.get("top_authorized"):
        return "confirm_top_entries"
    return {
        "resume": "wechat_action",
        "wechat": "phone_action",
        "phone": "reply",
    }[kind]


def _route_after_top_confirm(state: UnreadGraphState) -> str:
    """最终顶部入口确认通过后才允许进入文本回复。"""

    if state.get("terminal"):
        return "finalize"
    if state.get("recover_stage"):
        return "recover"
    return "reply" if state.get("top_entry_confirmed") else "finalize"


def _route_after_reply(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    if state.get("terminal"):
        return "finalize"
    if state.get("recover_stage"):
        return "recover"
    if state.get("reply_state") == "new_inbound_captured":
        return "decide"
    return "finish_conversation"


def _route_after_finish(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    return "finalize" if state.get("terminal") or state.get("target_conversation") else "return_list"


def _route_after_return(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    if state.get("terminal"):
        return "finalize"
    if state.get("stage") == "conversation_limit":
        return "restore_filter"
    if state.get("original_filter_active") is False and state.get("current_filter_active") is False:
        return "apply_filter"
    return "scan_list"


def _route_after_restore(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    return "finalize"


def _route_after_recover(state: UnreadGraphState) -> str:
    """条件边路由：根据图状态返回下一节点名。"""
    if state.get("terminal"):
        return "finalize"
    return state.get("recover_target_stage") or "scan_list"


def build_unread_graph(runtime: _UnreadRuntime, checkpointer: Any) -> Any:
    """编译未读 HR 正式业务图，节点串行并写入同步 SQLite 检查点。"""

    nodes = _UnreadGraphNodes(runtime)
    builder = StateGraph(UnreadGraphState)

    def monitor_node(name: str, func: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
        """把节点包进只读监控包装（node 事件、耗时、分支与停止哨兵）。"""

        return _node_monitor(name, func, runtime.journal)

    builder.add_node("admission", monitor_node("admission", nodes.admission))
    builder.add_node("read_foreground", monitor_node("read_foreground", nodes.read_foreground))
    builder.add_node("switch_app", monitor_node("switch_app", nodes.switch_app))
    builder.add_node("identify_page", monitor_node("identify_page", nodes.identify_page))
    builder.add_node("load_target", monitor_node("load_target", nodes.load_target))
    builder.add_node("open_messages", monitor_node("open_messages", nodes.open_messages))
    builder.add_node("apply_filter", monitor_node("apply_filter", nodes.apply_filter))
    builder.add_node("scan_list", monitor_node("scan_list", nodes.scan_list))
    builder.add_node("scroll_list", monitor_node("scroll_list", nodes.scroll_list))
    builder.add_node("resume_pending", monitor_node("resume_pending", nodes.resume_pending))
    builder.add_node("restore_pending_filter", monitor_node("restore_pending_filter", nodes.restore_filter))
    builder.add_node("open_capture", monitor_node("open_capture", nodes.open_capture))
    builder.add_node("review_context_frame", monitor_node("review_context_frame", nodes.review_context_frame))
    builder.add_node("infer_hr_intent", monitor_node("infer_hr_intent", nodes.infer_hr_intent))
    builder.add_node(
        "review_top_entries_parallel",
        monitor_node("review_top_entries_parallel", nodes.review_top_entries_parallel),
    )
    builder.add_node("infer_hr_intent_serial", monitor_node("infer_hr_intent_serial", nodes.infer_hr_intent_serial))
    builder.add_node("merge_conversation_results", monitor_node("merge_conversation_results", nodes.merge_conversation_results))
    builder.add_node("audit_capture_failure", monitor_node("audit_capture_failure", nodes.audit_capture_failure))
    builder.add_node("persist_conversation_results", monitor_node("persist_conversation_results", nodes.persist_conversation_results))
    builder.add_node("decide", monitor_node("decide", nodes.decide))
    builder.add_node("rejected_delete", monitor_node("rejected_delete", nodes.rejected_delete))
    builder.add_node("review_top_entries", monitor_node("review_top_entries", nodes.review_top_entries))
    builder.add_node("resume_action", monitor_node("resume_action", nodes.resume_action))
    builder.add_node("wechat_action", monitor_node("wechat_action", nodes.wechat_action))
    builder.add_node("phone_action", monitor_node("phone_action", nodes.phone_action))
    builder.add_node("confirm_top_entries", monitor_node("confirm_top_entries", nodes.confirm_top_entries))
    builder.add_node("reply", monitor_node("reply", nodes.reply))
    builder.add_node("finish_conversation", monitor_node("finish_conversation", nodes.finish_conversation))
    builder.add_node("return_list", monitor_node("return_list", nodes.return_list))
    builder.add_node("restore_filter", monitor_node("restore_filter", nodes.restore_filter))
    builder.add_node("recover", monitor_node("recover", nodes.recover))
    builder.add_node("finalize", monitor_node("finalize", nodes.finalize))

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
        "resume_action": "resume_action", "recover": "recover", "finalize": "finalize",
    })
    builder.add_conditional_edges("resume_action", lambda s: _route_after_action(s, "resume"), {
        "wechat_action": "wechat_action", "finalize": "finalize",
    })
    builder.add_conditional_edges("wechat_action", lambda s: _route_after_action(s, "wechat"), {
        "phone_action": "phone_action", "finalize": "finalize",
    })
    builder.add_conditional_edges("phone_action", lambda s: _route_after_action(s, "phone"), {
        "confirm_top_entries": "confirm_top_entries", "reply": "reply", "finalize": "finalize",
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
        "skipped_below_floor", "already_answered_skipped",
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
    max_seconds: int = 600,
    recursion_limit: int | None = None,
) -> dict[str, Any]:
    """同步执行未读正式图：复用根 operation 线程，检查点按业务库隔离。"""

    if type(max_seconds) is not int or max_seconds <= 0:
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
        from .hr_decision import decide_hr_intent, generate_holding_message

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
        journal=monitor.journal_for(root_operation),
    )
    config = graph_config(
        root_operation,
        recursion_limit=(
            recursion_limit
            if recursion_limit is not None
            else max(1000, min(50_000, max_seconds * 20))
        ),
    )
    checkpoint_file = checkpoint_path(business_db_path)
    resumed = False
    final_state: dict[str, Any]
    journal = runtime.journal
    device_trace = getattr(getattr(actions, "device", None), "trace", None)
    monitor.note_device_trace(journal, device_trace)
    # 分派已开启统一日志（CLI）时，run.start/end 由 dispatch_run 负责，避免重复。
    owns_journal = journal is not None and monitor.current_journal() is None
    if journal is not None and owns_journal:
        journal.emit("run.start", workflow="unread_messages", status="running")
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
        payload = _result_payload(
            runtime,
            {"status": "paused", "reason": "graph_execution_failed", "stage": "graph_execution"},
            resumed=resumed, created=created, checkpoint_file=checkpoint_file,
        ) | {"reason": "graph_execution_failed"}
        monitor.note_device_trace(journal, device_trace)
        monitor.emit_summary(
            journal, "unread_messages", status=payload.get("status"),
            reason=payload.get("reason"), counts=payload.get("counts"),
        )
        if journal is not None and owns_journal:
            journal.emit(
                "run.end", workflow="unread_messages", status=payload.get("status"),
                reason=payload.get("reason"), error_code="graph_execution_failed",
            )
        return payload
    finally:
        runtime.recovery["ui_recovery"] = ui_recovery.summary()
        runtime.counts["human_tasks_pending"] = records.pending_hr_followup_count(
            connection
        )
    payload = _result_payload(
        runtime, final_state, resumed=resumed, created=created,
        checkpoint_file=checkpoint_file,
    )
    monitor.note_device_trace(journal, device_trace)
    if journal is not None:
        monitor.emit_summary(
            journal, "unread_messages", status=payload.get("status"),
            reason=payload.get("reason"), counts=payload.get("counts"),
        )
        if owns_journal:
            journal.emit(
                "run.end", workflow="unread_messages", status=payload.get("status"),
                reason=payload.get("reason"),
            )
    return payload


__all__ = [
    "UNREAD_GRAPH_WORKFLOW_ID",
    "UnreadGraphState",
    "build_unread_graph",
    "run_unread_graph",
]
