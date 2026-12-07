"""定义未读 HR 的同步 LangGraph 骨架，图内调度前台判定与可恢复动作边界。

阶段 1 只交付共享入口、终态收尾和动作预留接线；正式业务节点按阶段 3 接续。
图外只做静态预检、依赖装配和输出，不替图执行前台读取或业务顺序。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict

from langgraph.graph import END, StateGraph

from workflows import records
from workflows.context import RunContext

from .graph_runtime import checkpoint_path, checkpoint_session, graph_config


UNREAD_GRAPH_WORKFLOW_ID = "unread_hr_graph"
# 页面类别本身不能承接业务动作；登录、弹窗和未知页只进入复核/暂停。
_ACTION_INELIGIBLE_PAGES = frozenset({"unknown", "login", "dialog"})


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
    page_identity: dict[str, Any] | None
    admission_ok: bool
    admission_reason: str | None
    switch_attempts: int
    max_switch_attempts: int
    switch_ok: bool
    action_type: str | None
    action_key: str | None
    pinned_action_type: str | None
    pinned_action_key: str | None
    pinned_identity: dict[str, Any] | None
    pinned_page_kind: str | None
    reservation_id: int | None
    action_authority: bool
    action_state: str
    action_result: str | None
    action_detail: dict[str, Any] | None
    holder_active: bool
    reconcile_attempts: int
    counts: dict[str, int]
    pause_reason: str | None
    terminal: str | None
    finished: bool


@dataclass
class UnreadGraphHooks:
    """由调用方装配的设备与业务能力；图只按稳定阶段调用。

    每个回调只返回稳定枚举、键和证据引用，不返回聊天正文、图片字节、
    设备句柄、凭据或模型原文。``identify_page`` 必须只读：它返回页面类别、
    当前稳定身份和目标动作计划，供图在动作前再次核对前台、页面和身份。
    ``execute_action``/``observe_action`` 收到的是业务库原预留的动作键、步骤、
    目标和预留 ID，不是可变图状态或新的 UI 计划。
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


def _valid_identity(identity: object) -> bool:
    """身份必须是非空稳定键字典；空字典不能承接必做业务动作。"""

    if not isinstance(identity, dict) or not identity:
        return False
    for key, value in identity.items():
        if not isinstance(key, str) or not key:
            return False
        if value is None or (isinstance(value, str) and not value.strip()):
            return False
    return True


def _same_identity(pinned: dict[str, Any], current: dict[str, Any]) -> bool:
    """要求当前身份包含原稳定目标的全部键值，避免错目标被执行。"""

    if not isinstance(pinned, dict) or not isinstance(current, dict):
        return False
    for key, value in pinned.items():
        if key not in current or current[key] != value:
            return False
    return True


def _identities_consistent(first: object, second: object) -> bool:
    """要求同一次动作的两次识页身份稳定键完全一致。"""

    if not _valid_identity(first) or not _valid_identity(second):
        return False
    return dict(first) == dict(second)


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
        page = self._current_page()
        if "terminal" in page:
            return page
        update: dict[str, Any] = {
            "stage": "page_identified",
            "page_kind": page["kind"],
            "page_identity": page["identity"],
        }
        plan = page["plan"]
        if isinstance(plan, dict) and plan.get("type") and plan.get("key"):
            update["action_type"] = str(plan["type"])
            update["action_key"] = str(plan["key"])
        return update

    def _current_page(self) -> dict[str, Any]:
        """只读取当前页面、身份和计划，不执行任何设备动作。"""

        outcome = _hook(self.hooks.identify_page)
        if outcome is None:
            return {"stage": "action_boundary", **_pause("page_identify_unavailable")}
        page_kind = outcome.get("page_kind")
        if not outcome.get("ok", False) or not page_kind or page_kind == "unknown":
            return {
                "stage": "action_boundary",
                **_pause(str(outcome.get("reason") or "page_unknown")),
            }
        identity = outcome.get("identity")
        plan = outcome.get("action")
        return {
            "kind": str(page_kind),
            "identity": identity if isinstance(identity, dict) else None,
            "plan": plan if isinstance(plan, dict) else None,
        }

    def _pinned_update(self, lease: records.GraphActionLease) -> dict[str, Any]:
        """记录本次绑定到的原稳定目标、步骤和预留，供审计与续接。"""

        return {
            "reservation_id": lease.decision_id,
            "pinned_action_type": lease.action_type,
            "pinned_action_key": lease.subject_key,
            "pinned_identity": lease.target,
            "pinned_page_kind": lease.page_kind,
            "reconcile_attempts": lease.reconcile_attempts,
        }

    def _result_update(
        self,
        result: str,
        evidence: dict[str, Any] | None,
        *,
        authority: bool,
    ) -> dict[str, Any]:
        """按已确认结果产生终态；未完成或未知必做动作绝不报告 completed。"""

        update: dict[str, Any] = {
            "stage": "action_recorded",
            "action_authority": authority,
            "action_state": result,
            "action_result": result,
            "action_detail": evidence if isinstance(evidence, dict) else None,
            "holder_active": False,
            "counts": records.graph_action_counts(self.ctx.connection, self.ctx.operation_id),
        }
        if result == "performed":
            update["terminal"] = "completed"
            update["pause_reason"] = None
        elif result == "not_performed":
            update.update(_pause("action_not_performed"))
        else:
            update.update(_pause("action_unknown"))
        return update

    def action_boundary(self, state: UnreadGraphState) -> dict[str, Any]:
        """设备动作前先按业务库原预留核对，再决定执行、观察或暂停。"""

        current = _hook(self.hooks.read_foreground)
        if current is None or current.get("foreground") != "boss":
            return {
                "stage": "action_boundary",
                **_pause("foreground_changed_before_action"),
            }
        page = self._current_page()
        if "terminal" in page:
            return page
        try:
            unresolved = records.unresolved_root_graph_action(
                self.ctx.connection,
                workflow_id=UNREAD_GRAPH_WORKFLOW_ID,
                operation_id=self.ctx.operation_id,
            )
            if unresolved is not None:
                return self._reconcile_existing(
                    unresolved, page["kind"], page["identity"]
                )
            action_type = state.get("action_type")
            if not action_type and isinstance(page.get("plan"), dict):
                action_type = page["plan"].get("type")
            lease = records.latest_root_graph_action(
                self.ctx.connection,
                workflow_id=UNREAD_GRAPH_WORKFLOW_ID,
                operation_id=self.ctx.operation_id,
                action_type=str(action_type) if action_type else None,
            )
            if lease is None:
                return self._start_planned_action(
                    state, page["kind"], page["identity"], page["plan"]
                )
            return self._reconcile_existing(lease, page["kind"], page["identity"])
        except records.RecordError:
            return {"stage": "action_boundary", **_pause("action_record_failed")}

    def _action_context(self, lease: records.GraphActionLease) -> dict[str, Any]:
        """只从业务库预留构造动作/观察上下文，不携带新 UI 计划或空快照。"""

        return {
            "operation_id": self.ctx.operation_id,
            "reservation_id": lease.decision_id,
            "action_type": lease.action_type,
            "action_key": lease.subject_key,
            "target": lease.target,
            "page_kind": lease.page_kind,
            "reconcile_attempts": lease.reconcile_attempts,
        }

    def _start_planned_action(
        self,
        state: UnreadGraphState,
        page_kind: str,
        identity: dict[str, Any] | None,
        plan: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """两次识页证据一致才建立动作；缺失、矛盾或空身份只暂停。"""

        action_type = state.get("action_type")
        action_key = state.get("action_key")
        planned_type = None
        planned_key = None
        if isinstance(plan, dict):
            if plan.get("type"):
                planned_type = str(plan["type"])
            if plan.get("key"):
                planned_key = str(plan["key"])
        if not action_type or not action_key:
            if planned_type or planned_key:
                return {"stage": "action_boundary", **_pause("plan_changed")}
            return {
                "stage": "business_ready",
                "action_state": "not_planned",
                "terminal": "completed",
            }
        if planned_type is None or planned_key is None:
            return {"stage": "action_boundary", **_pause("plan_missing")}
        if planned_key != str(action_key):
            return {"stage": "action_boundary", **_pause("plan_changed")}
        if planned_type != str(action_type):
            return {"stage": "action_boundary", **_pause("step_changed")}
        initial_page_kind = state.get("page_kind")
        if page_kind in _ACTION_INELIGIBLE_PAGES or initial_page_kind in _ACTION_INELIGIBLE_PAGES:
            return {"stage": "action_boundary", **_pause("page_not_actionable")}
        if initial_page_kind and page_kind != initial_page_kind:
            return {"stage": "action_boundary", **_pause("page_changed")}
        initial_identity = state.get("page_identity")
        if not _identities_consistent(initial_identity, identity):
            if not _valid_identity(initial_identity) or not _valid_identity(identity):
                return {"stage": "action_boundary", **_pause("identity_unavailable")}
            return {"stage": "action_boundary", **_pause("target_mismatch")}
        lease = records.reserve_graph_action(
            self.ctx,
            workflow_id=UNREAD_GRAPH_WORKFLOW_ID,
            action_type=str(action_type),
            subject_type="conversation",
            subject_key=str(action_key),
            payload={
                "target": dict(identity),
                "page_kind": page_kind,
                "step": str(action_type),
            },
        )
        if lease.authority:
            return self._execute(lease)
        return self._reconcile_existing(lease, page_kind, identity)

    def _execute(self, lease: records.GraphActionLease) -> dict[str, Any]:
        """首次取得执行权后在本机执行锁内执行一次并提交结果。"""

        hold = lease.hold
        if hold is None:
            hold = records.acquire_graph_action_hold(self.ctx.connection, lease.decision_id)
        if hold is None:
            return {
                "stage": "action_boundary", **self._pinned_update(lease),
                "holder_active": True, **_pause("reservation_active"),
            }
        try:
            outcome = _hook(self.hooks.execute_action, self._action_context(lease))
            result = _action_result(outcome)
            evidence = outcome.get("detail") if outcome else None
            records.record_graph_action_result(
                self.ctx, lease.decision_id, result,
                workflow_id=UNREAD_GRAPH_WORKFLOW_ID,
                subject_key=lease.subject_key or "",
                evidence=evidence if isinstance(evidence, dict) else None,
                observed=False,
            )
        finally:
            hold.release()
        return {
            **self._pinned_update(lease),
            **self._result_update(result, evidence, authority=True),
        }

    def _reconcile_existing(
        self,
        lease: records.GraphActionLease,
        page_kind: str,
        identity: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """核对原目标与预留；持有者、错目标或错步骤只暂停，绝不核销原预留。"""

        base = self._pinned_update(lease)
        hold = lease.hold
        try:
            if page_kind in _ACTION_INELIGIBLE_PAGES:
                return {"stage": "action_boundary", **base, **_pause("page_not_actionable")}
            if lease.page_kind and page_kind != lease.page_kind:
                return {"stage": "action_boundary", **base, **_pause("page_mismatch")}
            if not _valid_identity(lease.target):
                return {"stage": "action_boundary", **base, **_pause("identity_unavailable")}
            if not _valid_identity(identity):
                return {"stage": "action_boundary", **base, **_pause("identity_unavailable")}
            if not _same_identity(lease.target, identity):
                return {"stage": "action_boundary", **base, **_pause("target_mismatch")}
            if lease.state == "performed":
                return {
                    "stage": "action_recorded", **base,
                    **self._result_update("performed", None, authority=False),
                }
            if lease.state == "not_performed":
                return {
                    "stage": "action_recorded", **base,
                    **self._result_update("not_performed", None, authority=False),
                }
            if hold is None:
                if lease.holder_active:
                    return {
                        "stage": "action_boundary", **base, "holder_active": True,
                        **_pause("reservation_active"),
                    }
                hold = records.acquire_graph_action_hold(
                    self.ctx.connection, lease.decision_id
                )
            if hold is None:
                return {
                    "stage": "action_boundary", **base, "holder_active": True,
                    **_pause("reservation_active"),
                }
            latest = records.graph_action_by_id(
                self.ctx.connection,
                lease.decision_id,
                workflow_id=UNREAD_GRAPH_WORKFLOW_ID,
                subject_key=lease.subject_key or "",
            )
            if latest is None:
                return {"stage": "action_boundary", **base, **_pause("action_record_unreadable")}
            base = self._pinned_update(latest)
            if latest.state == "performed":
                return {
                    "stage": "action_recorded", **base,
                    **self._result_update("performed", None, authority=False),
                }
            if latest.state == "not_performed":
                return {
                    "stage": "action_recorded", **base,
                    **self._result_update("not_performed", None, authority=False),
                }
            observation = _hook(self.hooks.observe_action, self._action_context(latest))
            observed_key = observation.get("action_key") if observation else None
            observed_type = observation.get("action_type") if observation else None
            if observed_key is not None and str(observed_key) != (latest.subject_key or ""):
                return {
                    "stage": "action_boundary", **base,
                    **_pause("observation_target_mismatch"),
                }
            if observed_type is not None and str(observed_type) != (latest.action_type or ""):
                return {
                    "stage": "action_boundary", **base,
                    **_pause("observation_step_mismatch"),
                }
            result = _action_result(observation)
            evidence = observation.get("detail") if observation else None
            records.record_graph_action_result(
                self.ctx, latest.decision_id, result,
                workflow_id=UNREAD_GRAPH_WORKFLOW_ID,
                subject_key=latest.subject_key or "",
                evidence=evidence if isinstance(evidence, dict) else None,
                observed=True,
            )
            return {
                **base,
                "reconcile_attempts": latest.reconcile_attempts + 1,
                **self._result_update(result, evidence, authority=False),
            }
        finally:
            if hold is not None:
                hold.release()

    def finalize(self, state: UnreadGraphState) -> dict[str, Any]:
        """由图产生最终终态；未决动作保留根 operation，不跨批次收尾。"""

        terminal = state.get("terminal") or "paused"
        reason = state.get("pause_reason")
        counts = records.graph_action_counts(self.ctx.connection, self.ctx.operation_id)
        try:
            unresolved = records.has_unresolved_graph_action(
                self.ctx.connection,
                workflow_id=UNREAD_GRAPH_WORKFLOW_ID,
                operation_id=self.ctx.operation_id,
            )
        except records.RecordError:
            # 无法读取既有预留时不能臆测已收尾，保留根 operation 供人工核对。
            unresolved = True
            if terminal == "completed":
                terminal, reason = "paused", "action_record_unreadable"
        if terminal == "completed" and unresolved:
            terminal, reason = "paused", "unresolved_action_requires_reconciliation"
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
    """按持久阶段选择恢复核对节点；未绑定原预留时先重新识页取证。"""

    if state.get("pinned_action_key") or state.get("stage") == "action_recorded":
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
    interrupt_before: Sequence[str] | None = None,
) -> Any:
    """编译未读 HR 同步图，节点串行执行并写入同步 SQLite 检查点。

    ``interrupt_before`` 保留给调用方在指定节点前暂停（例如动作前人工确认
    或复验脚本构造 snapshot.next 场景）；生产入口默认不中断。
    """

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
    return builder.compile(
        checkpointer=checkpointer,
        interrupt_before=list(interrupt_before or ()),
    )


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
        "pinned_action_key": final_state.get("pinned_action_key"),
        "reconcile_attempts": final_state.get("reconcile_attempts"),
        "holder_active": final_state.get("holder_active"),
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
                    "holder_active": False,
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
                    "counts": records.graph_action_counts(connection, root_operation),
                }
                if initial_fields:
                    initial.update(dict(initial_fields))
                final_state = dict(graph.invoke(initial, config))
    except Exception:
        return _result_payload(
            operation_id=root_operation, created=created, resumed=resumed,
            final_state={"stage": "graph_execution", "terminal": None},
            counts=records.graph_action_counts(connection, root_operation),
            checkpoint_file=checkpoint_file,
            operation_open=True,
        ) | {"status": "failed", "reason": "graph_execution_failed"}

    counts = records.graph_action_counts(connection, root_operation)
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
