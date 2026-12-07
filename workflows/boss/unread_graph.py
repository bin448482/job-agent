"""定义未读 HR 的同步 LangGraph 骨架，图内调度前台判定与可恢复动作边界。

阶段 1 只交付共享入口、终态收尾和动作预留接线；正式业务节点按阶段 3 接续。
图外只做静态预检、依赖装配和输出，不替图执行前台读取或业务顺序。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict

from langgraph.graph import END, StateGraph

from workflows import records
from workflows.context import RunContext

from .graph_runtime import checkpoint_path, checkpoint_session, graph_config


UNREAD_GRAPH_WORKFLOW_ID = "unread_hr_graph"


class UnreadGraphState(TypedDict, total=False):
    """记录图内可持久化的稳定编排字段，不保存聊天正文或图片字节。"""

    workflow: str
    operation_id: str
    thread_id: str
    stage: str
    resumed: bool
    foreground: str
    foreground_package: str | None
    foreground_activity: str | None
    page_kind: str
    admission_ok: bool
    admission_reason: str | None
    switch_attempts: int
    max_switch_attempts: int
    switch_ok: bool
    action_type: str | None
    action_key: str | None
    reservation_id: int | None
    action_authority: bool
    action_state: str
    action_result: str | None
    action_detail: dict[str, Any] | None
    counts: dict[str, int]
    pause_reason: str | None
    terminal: str | None
    finished: bool


@dataclass
class UnreadGraphHooks:
    """由调用方装配的设备与业务能力；图只按稳定阶段调用。

    每个回调只返回稳定枚举、键和证据引用，不返回聊天正文、图片字节、
    设备句柄、凭据或模型原文。失败用稳定 ``reason`` 表达，异常由图折叠为
    不可用并进入暂停终态。
    """

    admission: Callable[[], dict[str, Any]]
    read_foreground: Callable[[], dict[str, Any]]
    switch_to_boss: Callable[[], dict[str, Any]]
    identify_page: Callable[[], dict[str, Any]]
    execute_action: Callable[[dict[str, Any]], dict[str, Any]]
    observe_action: Callable[[dict[str, Any]], dict[str, Any]]


def _hook(call: Callable[..., Any], *args: Any) -> dict[str, Any] | None:
    """调用注入能力并把异常折叠为不可用，避免细节进入图状态。"""

    try:
        result = call(*args) if args else call()
    except Exception:
        return None
    return result if isinstance(result, dict) else None


def _pause(reason: str) -> dict[str, Any]:
    """构造图内暂停终态；数据库仍保留未结根 operation 供复用线程。"""

    return {"terminal": "paused", "pause_reason": reason}


def _action_result(outcome: dict[str, Any] | None) -> str:
    """把动作或观察结果归一化为 performed/unknown/not_performed。"""

    if outcome is None:
        return "unknown"
    result = outcome.get("result")
    return result if result in {"performed", "unknown", "not_performed"} else "unknown"


class _UnreadGraphNodes:
    """把同步图节点绑定到同一根 operation、注入能力和动作预留记录。"""

    def __init__(self, ctx: RunContext, hooks: UnreadGraphHooks) -> None:
        self.ctx = ctx
        self.hooks = hooks

    def admission(self, state: UnreadGraphState) -> dict[str, Any]:
        """先做无设备业务准入；暂停后重启也重新核对，失败零设备短路。"""

        outcome = _hook(self.hooks.admission)
        if outcome is None:
            return {"stage": "admission", **_pause("admission_unavailable")}
        if not outcome.get("ok", False):
            return {
                "stage": "admission",
                **_pause(str(outcome.get("reason") or "admission_rejected")),
            }
        return {"stage": "admitted", "admission_ok": True, "admission_reason": None}

    def read_foreground(self, state: UnreadGraphState) -> dict[str, Any]:
        """在图内读取当前前台；BOSS 直接识页，其他应用进入切换分支。"""

        outcome = _hook(self.hooks.read_foreground)
        if outcome is None:
            return {"stage": "foreground_read", **_pause("foreground_unavailable")}
        foreground = outcome.get("foreground")
        if foreground not in {"boss", "other", "unknown"}:
            foreground = "unknown"
        update: dict[str, Any] = {
            "stage": "foreground_read",
            "foreground": foreground,
            "foreground_package": outcome.get("package"),
            "foreground_activity": outcome.get("activity"),
        }
        if foreground == "unknown":
            update.update(_pause("foreground_unknown"))
        return update

    def switch_app(self, state: UnreadGraphState) -> dict[str, Any]:
        """执行已有切换动作并重新读取前台；恢复时先复核前台再动作。"""

        current = _hook(self.hooks.read_foreground)
        if current is None:
            return {"stage": "switch_app", **_pause("foreground_unavailable")}
        if current.get("foreground") == "boss":
            return {
                "stage": "foreground_switched",
                "foreground": "boss",
                "foreground_package": current.get("package"),
                "foreground_activity": current.get("activity"),
                "switch_ok": True,
            }
        attempts = int(state.get("switch_attempts") or 0)
        max_attempts = int(state.get("max_switch_attempts") or 2)
        if attempts >= max_attempts:
            return {"stage": "switch_app", **_pause("foreground_switch_exhausted")}
        outcome = _hook(self.hooks.switch_to_boss)
        attempts += 1
        if outcome is None or not outcome.get("ok", False):
            reason = str((outcome or {}).get("reason") or "foreground_switch_failed")
            return {
                "stage": "switch_app",
                "switch_attempts": attempts,
                "switch_ok": False,
                **_pause(reason),
            }
        return {
            "stage": "foreground_switched",
            "switch_attempts": attempts,
            "switch_ok": True,
        }

    def identify_page(self, state: UnreadGraphState) -> dict[str, Any]:
        """在确认 BOSS 前台后识页；识页失败走图内暂停。"""

        current = _hook(self.hooks.read_foreground)
        if current is None or current.get("foreground") != "boss":
            return {"stage": "identify_page", **_pause("foreground_changed_before_identify")}
        outcome = _hook(self.hooks.identify_page)
        if outcome is None:
            return {"stage": "identify_page", **_pause("page_identify_unavailable")}
        page_kind = outcome.get("page_kind")
        if not outcome.get("ok", False) or not page_kind or page_kind == "unknown":
            return {
                "stage": "identify_page",
                **_pause(str(outcome.get("reason") or "page_unknown")),
            }
        update: dict[str, Any] = {"stage": "page_identified", "page_kind": str(page_kind)}
        plan = outcome.get("action")
        if isinstance(plan, dict) and plan.get("type") and plan.get("key"):
            update["action_type"] = str(plan["type"])
            update["action_key"] = str(plan["key"])
        return update

    def action_boundary(self, state: UnreadGraphState) -> dict[str, Any]:
        """在设备动作前原子预留，并按记录状态决定执行、观察或不重放。"""

        action_type = state.get("action_type")
        action_key = state.get("action_key")
        if not action_type or not action_key:
            return {
                "stage": "business_ready",
                "action_state": "not_planned",
                "terminal": "completed",
            }
        current = _hook(self.hooks.read_foreground)
        if current is None or current.get("foreground") != "boss":
            return {"stage": "action_boundary", **_pause(
                "foreground_changed_before_action"
            )}
        try:
            lease = records.reserve_graph_action(
                self.ctx,
                workflow_id=UNREAD_GRAPH_WORKFLOW_ID,
                action_type=str(action_type),
                subject_type="conversation",
                subject_key=str(action_key),
            )
            authority = lease.authority
            if authority:
                outcome = _hook(self.hooks.execute_action, dict(state))
                result = _action_result(outcome)
                detail = outcome.get("detail") if outcome else None
            elif lease.state == "reserved":
                observation = _hook(self.hooks.observe_action, dict(state))
                result = _action_result(observation)
                detail = observation.get("detail") if observation else None
                authority = False
            else:
                result = lease.state
                detail = None
            records.record_graph_action_result(
                self.ctx, lease.decision_id, result,
                workflow_id=UNREAD_GRAPH_WORKFLOW_ID,
                subject_key=str(action_key),
                payload=detail if isinstance(detail, dict) else None,
            )
        except records.RecordError:
            return {"stage": "action_boundary", **_pause("action_record_failed")}
        update: dict[str, Any] = {
            "stage": "action_recorded",
            "reservation_id": lease.decision_id,
            "action_authority": authority,
            "action_state": result,
            "action_result": result,
            "action_detail": detail if isinstance(detail, dict) else None,
            "counts": records.graph_action_counts(
                self.ctx.connection, UNREAD_GRAPH_WORKFLOW_ID
            ),
        }
        if result == "unknown":
            update.update(_pause("action_unknown"))
        else:
            update["terminal"] = "completed"
            update["pause_reason"] = None
        return update

    def finalize(self, state: UnreadGraphState) -> dict[str, Any]:
        """由图产生最终终态；完成时收尾 operation，暂停保留根线程。"""

        terminal = state.get("terminal") or "paused"
        reason = state.get("pause_reason")
        counts = records.graph_action_counts(self.ctx.connection, UNREAD_GRAPH_WORKFLOW_ID)
        if terminal in {"completed", "failed"}:
            try:
                records.finalize_operation(
                    self.ctx, status=terminal, reason=reason, completed=0,
                    detail={"graph": True},
                )
            except records.RecordError:
                terminal, reason = "failed", "operation_finalize_failed"
        return {
            "stage": "finalized",
            "terminal": terminal,
            "pause_reason": reason,
            "finished": True,
            "counts": counts,
        }


def _resume_target(state: UnreadGraphState) -> str:
    """按持久阶段选择恢复核对节点，避免恢复时先走无关业务节点。"""

    if state.get("action_key") and state.get("action_state") in {
        "reserved", "performed", "unknown",
    }:
        return "action_boundary"
    if state.get("stage") in {"action_recorded", "business_ready"}:
        return "action_boundary"
    return "identify_page"


def _route_after_admission(state: UnreadGraphState) -> str:
    """准入失败时零设备动作短路到收尾。"""

    return "finalize" if state.get("terminal") else "read_foreground"


def _route_after_foreground(state: UnreadGraphState) -> str:
    """按当前前台决定识页、切换或暂停；恢复时走准确的核对节点。"""

    if state.get("terminal"):
        return "finalize"
    foreground = state.get("foreground")
    if foreground == "boss":
        if state.get("resumed") and _resume_target(state) == "action_boundary":
            return "action_boundary"
        return "identify_page"
    if foreground == "other":
        return "switch_app"
    return "finalize"


def _route_after_switch(state: UnreadGraphState) -> str:
    """切换成功后必须重新读取前台确认。"""

    if state.get("terminal"):
        return "finalize"
    return "read_foreground"


def _route_after_identify(state: UnreadGraphState) -> str:
    """识页成功才进入动作边界。"""

    return "finalize" if state.get("terminal") else "action_boundary"


def build_unread_graph(
    *,
    ctx: RunContext,
    hooks: UnreadGraphHooks,
    checkpointer: Any,
) -> Any:
    """编译未读 HR 同步图，节点串行执行并写入同步 SQLite 检查点。"""

    nodes = _UnreadGraphNodes(ctx, hooks)
    builder = StateGraph(UnreadGraphState)
    builder.add_node("admission", nodes.admission)
    builder.add_node("read_foreground", nodes.read_foreground)
    builder.add_node("switch_app", nodes.switch_app)
    builder.add_node("identify_page", nodes.identify_page)
    builder.add_node("action_boundary", nodes.action_boundary)
    builder.add_node("finalize", nodes.finalize)
    builder.set_entry_point("admission")
    builder.add_conditional_edges("admission", _route_after_admission, {
        "read_foreground": "read_foreground",
        "finalize": "finalize",
    })
    builder.add_conditional_edges("read_foreground", _route_after_foreground, {
        "identify_page": "identify_page",
        "switch_app": "switch_app",
        "action_boundary": "action_boundary",
        "finalize": "finalize",
    })
    builder.add_conditional_edges("switch_app", _route_after_switch, {
        "read_foreground": "read_foreground",
        "finalize": "finalize",
    })
    builder.add_conditional_edges("identify_page", _route_after_identify, {
        "action_boundary": "action_boundary",
        "finalize": "finalize",
    })
    builder.add_edge("action_boundary", "finalize")
    builder.add_edge("finalize", END)
    return builder.compile(checkpointer=checkpointer)


def _result_payload(
    *,
    operation_id: str,
    created: bool,
    resumed: bool,
    final_state: Mapping[str, Any],
    counts: dict[str, int],
    checkpoint_file: Path,
    operation_open: bool,
) -> dict[str, Any]:
    """构造不含聊天正文、模型原文或证据绝对路径的图运行摘要。"""

    terminal = final_state.get("terminal")
    status = {"completed": "completed", "failed": "failed"}.get(str(terminal), "paused")
    return {
        "workflow": UNREAD_GRAPH_WORKFLOW_ID,
        "operation_id": operation_id,
        "thread_id": operation_id,
        "thread_created": created,
        "resumed": resumed,
        "status": status,
        "terminal": terminal,
        "stage": final_state.get("stage"),
        "pause_reason": final_state.get("pause_reason"),
        "foreground": final_state.get("foreground"),
        "page_kind": final_state.get("page_kind"),
        "switch_attempts": final_state.get("switch_attempts"),
        "action_state": final_state.get("action_state"),
        "action_authority": final_state.get("action_authority"),
        "counts": counts,
        "operation_open": operation_open,
        "checkpoint_path": str(checkpoint_file),
    }


def run_unread_graph(
    connection: sqlite3.Connection,
    *,
    business_db_path: str | Path,
    hooks: UnreadGraphHooks,
    workflow_id: str = UNREAD_GRAPH_WORKFLOW_ID,
    platform: str = "boss",
    operation_id: str | None = None,
    initial_fields: Mapping[str, Any] | None = None,
    max_seconds: int = 600,
    recursion_limit: int = 25,
) -> dict[str, Any]:
    """同步执行未读图：复用根 operation 线程，检查点按业务库隔离。

    图外只做依赖装配与输出；前台读取、切换、识页、动作预留和终态都由图节点调度。
    """

    if type(max_seconds) is not int or max_seconds <= 0:
        raise records.RecordError("max_seconds_invalid")
    root_operation, created = records.ensure_root_operation(
        connection, workflow_id=workflow_id, platform=platform, operation_id=operation_id,
    )
    ctx = RunContext(connection=connection, operation_id=root_operation, max_seconds=max_seconds)
    config = graph_config(root_operation, recursion_limit=recursion_limit)
    checkpoint_file = checkpoint_path(business_db_path)
    resumed = False
    final_state: dict[str, Any]
    try:
        with checkpoint_session(business_db_path) as saver:
            graph = build_unread_graph(ctx=ctx, hooks=hooks, checkpointer=saver)
            snapshot = graph.get_state(config)
            values = dict(snapshot.values or {})
            pending = tuple(snapshot.next or ())
            if pending:
                resumed = True
                final_state = dict(graph.invoke(None, config))
            elif values.get("terminal") in {"paused", "failed"}:
                resumed = True
                seed = dict(values)
                seed.update({
                    "resumed": True, "finished": False, "terminal": None,
                    "pause_reason": None, "switch_attempts": 0,
                })
                final_state = dict(graph.invoke(seed, config))
            elif values.get("terminal") == "completed":
                final_state = values
            else:
                initial: dict[str, Any] = {
                    "workflow": workflow_id,
                    "operation_id": root_operation,
                    "thread_id": root_operation,
                    "stage": "start",
                    "resumed": False,
                    "finished": False,
                    "switch_attempts": 0,
                    "max_switch_attempts": 2,
                    "counts": records.graph_action_counts(connection, workflow_id),
                }
                if initial_fields:
                    initial.update(dict(initial_fields))
                final_state = dict(graph.invoke(initial, config))
    except Exception:
        return _result_payload(
            operation_id=root_operation, created=created, resumed=resumed,
            final_state={"stage": "graph_execution", "terminal": None},
            counts=records.graph_action_counts(connection, workflow_id),
            checkpoint_file=checkpoint_file,
            operation_open=True,
        ) | {"status": "failed", "reason": "graph_execution_failed"}

    counts = records.graph_action_counts(connection, workflow_id)
    row = connection.execute(
        "SELECT final_status FROM operation_records WHERE operation_id = ?",
        (root_operation,),
    ).fetchone()
    return _result_payload(
        operation_id=root_operation,
        created=created,
        resumed=resumed,
        final_state=final_state,
        counts=counts,
        checkpoint_file=checkpoint_file,
        operation_open=row is not None and row[0] is None,
    )


__all__ = [
    "UNREAD_GRAPH_WORKFLOW_ID",
    "UnreadGraphHooks",
    "UnreadGraphState",
    "build_unread_graph",
    "run_unread_graph",
]
