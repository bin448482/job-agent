"""Validate external workflow decisions and run approved actions with audit records."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import uuid4


@dataclass(frozen=True, slots=True)
class WorkflowDecision:
    """描述外部提交的动作决定、参数和授权结论。"""

    action: str
    authorized: bool
    parameters: Mapping[str, Any] = field(default_factory=dict)
    decision_id: str = field(default_factory=lambda: uuid4().hex)
    reason: str | None = None

    def __post_init__(self) -> None:
        """校验决定边界字段，并复制参数映射以隔离调用方后续修改。"""
        if not isinstance(self.action, str) or not self.action.strip():
            raise ValueError("decision action must be a non-empty string")
        if type(self.authorized) is not bool:
            raise ValueError("decision authorized must be a boolean")
        if not isinstance(self.parameters, Mapping):
            raise ValueError("decision parameters must be a mapping")
        if not isinstance(self.decision_id, str) or not self.decision_id.strip():
            raise ValueError("decision_id must be a non-empty string")
        if self.reason is not None and not isinstance(self.reason, str):
            raise ValueError("decision reason must be a string or None")
        object.__setattr__(self, "parameters", dict(self.parameters))

    @classmethod
    def from_value(cls, value: WorkflowDecision | Mapping[str, Any]) -> WorkflowDecision:
        """把 Python 对象或 CLI/Orca 映射转换为经过校验的决定。"""
        if isinstance(value, cls):
            return value
        if not isinstance(value, Mapping):
            raise ValueError("each decision must be a WorkflowDecision or mapping")
        try:
            return cls(
                action=value["action"],
                authorized=value["authorized"],
                parameters=value.get("parameters", {}),
                decision_id=value.get("decision_id", uuid4().hex),
                reason=value.get("reason"),
            )
        except KeyError as error:
            raise ValueError(f"decision is missing required field: {error.args[0]}") from error


@dataclass(slots=True)
class WorkflowActionResult:
    """保存单个决定对应的执行状态、返回值或错误。"""

    decision_id: str
    action: str
    status: str
    value: Any = None
    error: str | None = None


@dataclass(slots=True)
class WorkflowResult:
    """汇总工作流状态、有效决定、动作结果和审计错误。"""

    workflow_name: str
    status: str
    decisions: list[WorkflowDecision] = field(default_factory=list)
    actions: list[WorkflowActionResult] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class WorkflowDatabase(Protocol):
    """定义工作流所需的最小审计数据库写入接口。"""

    def record_workflow_decision(
        self, record: Mapping[str, Any]
    ) -> None | Awaitable[None]:
        """持久化一条 workflow_decisions 记录。"""

    def record_operation(self, record: Mapping[str, Any]) -> None | Awaitable[None]:
        """持久化一条 operation_records 记录。"""


WorkflowAction = Callable[[Mapping[str, Any]], Any | Awaitable[Any]]
ActionFactory = Callable[[str], WorkflowAction | Awaitable[WorkflowAction]]


def run_workflow(
    workflow_name: str,
    decisions: Iterable[WorkflowDecision | Mapping[str, Any]],
    *,
    actions_factory: ActionFactory,
    database_adapter: WorkflowDatabase,
) -> WorkflowResult:
    """同步执行经验证和授权的决定，并记录决定与操作结果。"""
    _validate_dependencies(workflow_name, actions_factory, database_adapter)
    result = WorkflowResult(workflow_name=workflow_name, status="completed")

    for raw_decision in decisions:
        try:
            decision = WorkflowDecision.from_value(raw_decision)
        except (TypeError, ValueError) as error:
            message = str(error)
            result.errors.append(message)
            result.actions.append(
                WorkflowActionResult("", "<invalid>", "invalid", error=message)
            )
            continue

        result.decisions.append(decision)
        decision_status = "authorized" if decision.authorized else "unauthorized"
        decision_record = _decision_record(workflow_name, decision, decision_status)
        _record_sync(database_adapter, "record_workflow_decision", decision_record, result.errors)

        if not decision.authorized:
            action_result = WorkflowActionResult(
                decision.decision_id, decision.action, "unauthorized"
            )
        else:
            try:
                action = actions_factory(decision.action)
                if not callable(action):
                    raise TypeError(f"no callable action registered for {decision.action!r}")
                value = action(decision.parameters)
                if inspect.isawaitable(value):
                    close = getattr(value, "close", None)
                    if callable(close):
                        close()
                    raise TypeError("synchronous workflow received an awaitable action")
                action_result = WorkflowActionResult(
                    decision.decision_id, decision.action, "completed", value=value
                )
            except Exception as error:
                message = _error_message(error)
                result.errors.append(message)
                action_result = WorkflowActionResult(
                    decision.decision_id, decision.action, "failed", error=message
                )

        result.actions.append(action_result)
        _record_sync(
            database_adapter,
            "record_operation",
            _operation_record(workflow_name, decision, action_result),
            result.errors,
        )

    result.status = _workflow_status(result.actions, result.errors)
    return result


async def run_workflow_async(
    workflow_name: str,
    decisions: Iterable[WorkflowDecision | Mapping[str, Any]],
    *,
    actions_factory: ActionFactory,
    database_adapter: WorkflowDatabase,
) -> WorkflowResult:
    """异步执行经验证和授权的决定，并兼容同步或异步依赖。"""
    _validate_dependencies(workflow_name, actions_factory, database_adapter)
    result = WorkflowResult(workflow_name=workflow_name, status="completed")

    for raw_decision in decisions:
        try:
            decision = WorkflowDecision.from_value(raw_decision)
        except (TypeError, ValueError) as error:
            message = str(error)
            result.errors.append(message)
            result.actions.append(
                WorkflowActionResult("", "<invalid>", "invalid", error=message)
            )
            continue

        result.decisions.append(decision)
        decision_status = "authorized" if decision.authorized else "unauthorized"
        await _record_async(
            database_adapter,
            "record_workflow_decision",
            _decision_record(workflow_name, decision, decision_status),
            result.errors,
        )

        if not decision.authorized:
            action_result = WorkflowActionResult(
                decision.decision_id, decision.action, "unauthorized"
            )
        else:
            try:
                action = actions_factory(decision.action)
                if inspect.isawaitable(action):
                    action = await action
                if not callable(action):
                    raise TypeError(f"no callable action registered for {decision.action!r}")
                value = action(decision.parameters)
                if inspect.isawaitable(value):
                    value = await value
                action_result = WorkflowActionResult(
                    decision.decision_id, decision.action, "completed", value=value
                )
            except Exception as error:
                message = _error_message(error)
                result.errors.append(message)
                action_result = WorkflowActionResult(
                    decision.decision_id, decision.action, "failed", error=message
                )

        result.actions.append(action_result)
        await _record_async(
            database_adapter,
            "record_operation",
            _operation_record(workflow_name, decision, action_result),
            result.errors,
        )

    result.status = _workflow_status(result.actions, result.errors)
    return result


def _validate_dependencies(
    workflow_name: str, actions_factory: ActionFactory, database_adapter: WorkflowDatabase
) -> None:
    """在执行任何决定前检查工作流名称和注入依赖。"""
    if not isinstance(workflow_name, str) or not workflow_name.strip():
        raise ValueError("workflow_name must be a non-empty string")
    if not callable(actions_factory):
        raise TypeError("actions_factory must be callable")
    if database_adapter is None:
        raise TypeError("database_adapter is required")


def _decision_record(
    workflow_name: str, decision: WorkflowDecision, status: str
) -> dict[str, Any]:
    """构造适配器写入 workflow_decisions 的字段。"""
    return {
        "workflow_name": workflow_name,
        "decision_id": decision.decision_id,
        "action": decision.action,
        "authorized": decision.authorized,
        "parameters": dict(decision.parameters),
        "reason": decision.reason,
        "status": status,
    }


def _operation_record(
    workflow_name: str, decision: WorkflowDecision, action_result: WorkflowActionResult
) -> dict[str, Any]:
    """构造适配器写入 operation_records 的字段。"""
    return {
        "workflow_name": workflow_name,
        "operation_id": decision.decision_id,
        "action": decision.action,
        "status": action_result.status,
        "result": action_result.value,
        "error": action_result.error,
    }


def _record_sync(
    database_adapter: WorkflowDatabase,
    method_name: str,
    record: Mapping[str, Any],
    errors: list[str],
) -> None:
    """同步写入一条审计记录，并把适配器错误加入工作流结果。"""
    try:
        method = getattr(database_adapter, method_name, None)
        if not callable(method):
            raise TypeError(f"database_adapter must implement {method_name}()")
        value = method(record)
        if inspect.isawaitable(value):
            close = getattr(value, "close", None)
            if callable(close):
                close()
            raise TypeError(f"synchronous database adapter returned an awaitable from {method_name}()")
    except Exception as error:
        errors.append(f"{method_name}: {_error_message(error)}")


async def _record_async(
    database_adapter: WorkflowDatabase,
    method_name: str,
    record: Mapping[str, Any],
    errors: list[str],
) -> None:
    """同步或异步写入一条审计记录，并保留适配器错误。"""
    try:
        method = getattr(database_adapter, method_name, None)
        if not callable(method):
            raise TypeError(f"database_adapter must implement {method_name}()")
        value = method(record)
        if inspect.isawaitable(value):
            await value
    except Exception as error:
        errors.append(f"{method_name}: {_error_message(error)}")


def _workflow_status(actions: list[WorkflowActionResult], errors: list[str]) -> str:
    """根据动作结果和审计错误计算整体工作流状态。"""
    if not actions and not errors:
        return "completed"
    completed = sum(action.status == "completed" for action in actions)
    if completed == len(actions) and not errors:
        return "completed"
    if completed:
        return "partial"
    if actions and all(action.status == "unauthorized" for action in actions) and not errors:
        return "unauthorized"
    return "failed"


def _error_message(error: Exception) -> str:
    """格式化异常类型和消息，供调用方与 operation_records 检索。"""
    detail = str(error).strip()
    return f"{type(error).__name__}: {detail}" if detail else type(error).__name__
