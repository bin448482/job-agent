"""提供未读 HR 图共享依赖和无状态辅助函数。未读 HR 正式 workflow 的同步 LangGraph：从首次前台读取驱动到批次收尾。

图内节点依次完成业务准入、首次前台读取、切换后复核、识页、导航消息页、原筛选
记录与应用、列表循环挑选、打开并持久化双方上下文、基于已存上下文做 HR 语义
判断、三个顶部动作、最终文本回复、异常单步恢复、返回列表、筛选恢复与收尾。
图外只做静态预检、依赖装配、单行 JSON/退出码和资源释放。

业务事实仍写入现有 SQLite 七表：每次采集是独立快照，顶部动作按会话+动作类型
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
from workflows import records
from workflows.context import RunContext

from ..checkpoint import CheckpointStore, target_payload
from ..graph_runtime import checkpoint_path, checkpoint_session, graph_config, prune_checkpoint_threads
from ..unread_capture import (
    begin_capture_unread,
    begin_resume_unread,
    collect_capture,
    commit_capture,
    load_saved_conversation_ref,
    message_key_for,
    prepare_capture,
)
from ..unread_recovery import (
    MODAL_RECOVERY_ERROR_REASONS,
    UnreadRecovery,
    save_evidence,
)
from ..unread_visual import (
    CapturedFrame,
    VisualEvidenceStore,
    capture_frame,
    frame_from_evidence,
    review_stage,
    review_top_entries as run_top_entry_review,
)

if True:  # 延迟导入业务 helper，避免与 unread_messages 入口形成循环。
    from ..unread_messages import (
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
        _recorded_outbound_contents,
        _recorded_outbound_for_conversation,
        _task_record,
        _timeout,
    )



from .state import *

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

_ATTACHMENT_CONTACT_REASON_CODES = frozenset({
    "attachment_action_requires_todo", "contact_exchange_requires_todo",
})


def _attachment_contact_manual_review(parameters: dict[str, Any]) -> bool:
    """判断参数是否为纯附件/联系方式单一人工分支（仅 matched 且无缺失事实稳定）。"""

    reason_codes = parameters.get("human_reason_codes")
    role_fit = parameters.get("role_fit")
    return (
        (role_fit is None or role_fit == "matched")
        and parameters.get("response_mode") in {"human_review", "none"}
        and parameters.get("intent") == "needs_human"
        and isinstance(reason_codes, list)
        and bool(reason_codes)
        and set(reason_codes).issubset(_ATTACHMENT_CONTACT_REASON_CODES)
        and not parameters.get("missing_fact_keys")
    )


def _skip_top_actions(parameters: dict[str, Any]) -> bool:
    """判断本次决定是否跳过顶部三动作；兼容尚未写入新字段的旧决定记录。

    ``HrDecision.skip_top_actions`` 为真时通常由调用方写入显式字段；同时承认与之一并
    写入的 ``below_salary_floor``/``role_mismatch`` 原因码，并执行最终决定门控：
    只有 ``role_fit=matched`` 且（``intent=interested`` 或纯附件/联系方式单一人工
    分支）才允许顶部动作，其余 needs_human/uncertain/rejected/解析失败/未知角色
    匹配一律跳过。
    """

    if parameters.get("skip_top_actions") is True:
        return True
    if parameters.get("missing_fact_keys"):
        return True
    reason_codes = parameters.get("human_reason_codes") or []
    if any(code in reason_codes for code in ("below_salary_floor", "role_mismatch")):
        return True
    role_fit = parameters.get("role_fit")
    if role_fit is not None and role_fit != "matched":
        return True
    intent = parameters.get("intent")
    if intent is not None and intent != "interested":
        return not (
            role_fit == "matched"
            and _attachment_contact_manual_review(parameters)
        )
    return False


def _top_actions_allowed(state: UnreadGraphState) -> bool:
    """二次门控：仅最终 matched 的 interested 或纯附件/联系方式人工分支允许顶部动作。"""

    if state.get("skip_top_actions"):
        return False
    role_fit = state.get("role_fit")
    if role_fit is not None and role_fit != "matched":
        return False
    intent = state.get("intent")
    if intent is None or intent == "interested":
        return True
    if intent == "needs_human":
        return (
            role_fit == "matched"
            and state.get("action_confirmation_pending") is True
            and state.get("response_mode") in {"human_review", "none"}
        )
    return False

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
    """判断本次会话是否授权至少一个顶部动作，允许先生成固定确认语。

    ``skip_top_actions``（薪资低于本机底线）时不执行任何顶部动作，因此不得声称
    简历已发送；该分支保持用户要求不变，仍跳过顶部入口。
    """

    return bool(state.get("top_authorized")) and not state.get("skip_top_actions")

def _action_confirmation_required(parameters: dict[str, Any]) -> bool:
    """仅对附件/联系方式单一人工原因延迟最终回复决定。

    模型可能把附件/联系方式请求判为 human_review，也可能直接判为 none；两种模式
    都在顶部动作授权后允许使用固定确认句，其他人工原因或混合原因不覆盖。
    """

    return _attachment_contact_manual_review(parameters)


_RESUME_AFTER_OBSERVATIONS = frozenset({"resume_check_appeared", "resume_requesting"})


def _resume_after_confirmed(review: Any) -> bool:
    """判断简历点击后的视觉审核是否明确出现对勾/请求中。"""

    if review is None or not getattr(review, "passed", False):
        return False
    observation = getattr(review, "observation", None)
    return getattr(observation, "observed_page", None) in _RESUME_AFTER_OBSERVATIONS

def _confirmation_reply_text(
    text: str, connection: sqlite3.Connection, capture_key: Any, profile: Any,
) -> str | None:
    """为固定动作确认语按本次快照及已记录出站状态追加/去重披露句并核对正文边界。"""

    capture = records.load_hr_capture(connection, capture_key) if isinstance(capture_key, str) else None
    if capture is None:
        return None
    from ..hr_decision import (
        _append_disclosure,
        _remove_disclosure_if_present,
    )

    disclosure_status = _disclosure_status(
        capture, profile,
        recorded_outbound=_recorded_outbound_for_conversation(connection, capture),
    )
    reply = (
        _append_disclosure(text, profile.identity.disclosure)
        if disclosure_status in {"unknown", "not_disclosed"}
        else _remove_disclosure_if_present(text, profile.identity.disclosure)
    )
    body = reply.replace(profile.identity.disclosure, "")
    if not reply or len(reply) > 1_000 or any(character.isdigit() for character in body):
        return None
    return reply


def _normalize_reply_before_send(text, connection, capture, profile):
    """发送前按同会话已记录出站再核对一次：历史已披露时移除当前重复披露句。"""

    disclosure = getattr(getattr(profile, "identity", None), "disclosure", None)
    if not isinstance(text, str) or not text or not isinstance(disclosure, str) or not disclosure:
        return text
    status = _disclosure_status(
        capture, profile,
        recorded_outbound=_recorded_outbound_for_conversation(connection, capture),
    )
    if status != "disclosed":
        return text
    from ..hr_decision import _remove_disclosure_if_present

    return _remove_disclosure_if_present(text, disclosure)


def _normalize_holding_reply_before_send(text, connection, capture, profile):
    """发送前校验等待/人工审核文本：去重披露并拒绝悬空引导语，必要时回退固定安全句。"""

    disclosure = getattr(getattr(profile, "identity", None), "disclosure", None)
    if not isinstance(disclosure, str) or not disclosure:
        return None
    status = _disclosure_status(
        capture, profile,
        recorded_outbound=_recorded_outbound_for_conversation(connection, capture),
    )
    from ..hr_decision import resolve_holding_reply

    reply, _ = resolve_holding_reply(
        text, disclosure, disclosed=status == "disclosed",
    )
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
    unread_value = payload.get("unread")
    return ConversationSummary(
        ref=ref,
        unread=unread_value if isinstance(unread_value, bool) else None,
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
            finally:
                release_holds = getattr(self, "_release_graph_action_holds", None)
                if callable(release_holds):
                    release_holds()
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


__all__ = [name for name in globals() if not name.startswith("__")]
