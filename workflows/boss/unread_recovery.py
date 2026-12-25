"""编排未读工作流异常取证、受限恢复计划和单步弹窗确认。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from actions.boss import (
    BossActionError,
    BossActions,
    ClickableCandidate,
    PageKind,
    PageState,
    RecoveryEvidence,
    dialog_candidates,
    is_dismiss_label,
)
from actions.boss.messages import ConversationRef
from config.settings import Settings
from llm.client import JsonCallResult, Transport, request_json
from llm.preflight import validate_prompt_file
from llm.schemas import (
    DeviceRecoveryPlan,
    DeviceRecoveryRequest,
    UiRecoveryCandidate,
    UiRecoveryPlan,
    UiRecoveryRequest,
    validate_ui_recovery_plan,
)
from workflows import records
from workflows.context import RunContext

from .checkpoint import CheckpointStore, target_payload

_PROMPT_DIRECTORY = Path(__file__).resolve().parents[2] / "llm" / "prompts"
_KNOWN_ACKNOWLEDGMENT_LABELS = ("知道了", "我知道了")
_MAX_EXTRA_ATTEMPTS = 2


def _timeout(ctx: RunContext) -> float:
    """把恢复取证和点击限制在本次运行剩余总预算内。"""

    remaining = min(ctx.remaining_seconds(), ctx.timeout_s)
    if remaining <= 0:
        raise records.RecordError("recovery_budget_exhausted")
    return remaining


def _page_kind(value: PageKind) -> str:
    """把动作层页面枚举映射为 LLM 恢复合同允许的有限页面类型。"""

    if value in {PageKind.CHAT, PageKind.MESSAGES, PageKind.JOBS, PageKind.JOB_DETAIL}:
        return value.value
    return "unknown"


def _candidate_role(candidate: ClickableCandidate) -> str:
    """仅按可复核标签和资源标识给候选分配有限角色，不猜测隐藏含义。"""

    label = candidate.label or ""
    resource = (candidate.resource_id or "").casefold()
    if is_dismiss_label(candidate.label):
        return "dialog_dismiss"
    if "dialog" in resource:
        return "dialog"
    if label in {"返回", "后退"} or "back" in resource:
        return "back"
    if label in {"重试", "再试一次"} or "retry" in resource:
        return "retry"
    if "input" in resource or "edit" in resource:
        return "text_input"
    if "recycler" in resource or "list" in resource:
        return "list_item"
    return "other"


def _request_candidates(evidence: RecoveryEvidence) -> list[UiRecoveryCandidate]:
    """把弹窗内候选绑定为有界、可复现 ID 的 LLM 请求项。"""

    candidates: list[UiRecoveryCandidate] = []
    dialog_items = sorted(
        dialog_candidates(evidence.ui_xml),
        key=lambda item: 0 if is_dismiss_label(item.label) else 1,
    )
    for candidate in dialog_items[:24]:
        if candidate.ambiguous:
            continue
        candidates.append(UiRecoveryCandidate(
            candidate_id=candidate.candidate_id,
            role=_candidate_role(candidate),
            label=candidate.label,
        ))
    return candidates


def _dialog_scope_candidates(evidence: RecoveryEvidence) -> tuple[ClickableCandidate, ...]:
    """只取弹窗内候选项，避免底层聊天同名控件影响恢复唯一性。"""

    return dialog_candidates(evidence.ui_xml)


def _dismiss_candidates(evidence: RecoveryEvidence) -> list[ClickableCandidate]:
    """返回弹窗内程序绑定为关闭/知悉语义的候选。"""

    return [
        candidate for candidate in _dialog_scope_candidates(evidence)
        if is_dismiss_label(candidate.label)
    ]


def _write_atomic(path: Path, data: bytes) -> None:
    """原子写入本地证据，避免进程中断留下半个文件。"""

    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    temporary.replace(path)


def _write_page_evidence(
    root: str | Path,
    evidence: RecoveryEvidence,
    *,
    operation_id: str,
    sequence: int,
    stage: str,
) -> str | None:
    """把页面 XML、截图和前台状态原子写入忽略目录并返回相对引用。

    操作或阶段标识非法时返回 None，由调用方按各自错误合同处理；文件写入失败
    抛出 OSError，同样由调用方决定是否包装。
    """

    safe_operation = "".join(
        character for character in operation_id if character.isalnum() or character in "-_"
    )
    safe_stage = "".join(
        character for character in stage if character.isalnum() or character in "-_"
    )
    if not safe_operation or not safe_stage:
        return None
    relative = f"{safe_operation}/{sequence:03d}-{safe_stage}"
    directory = Path(root) / relative
    directory.mkdir(parents=True, exist_ok=True)
    _write_atomic(directory / "ui.xml", evidence.ui_xml.encode("utf-8"))
    _write_atomic(directory / "screen.png", evidence.screenshot)
    foreground = {
        "page_kind": evidence.page.kind.value,
        "package": evidence.page.package,
        "activity": evidence.page.activity,
        "markers": list(evidence.page.markers),
    }
    _write_atomic(
        directory / "foreground.json",
        json.dumps(foreground, ensure_ascii=False, indent=2).encode("utf-8"),
    )
    return relative


def save_evidence(
    root: str | Path,
    evidence: RecoveryEvidence,
    *,
    operation_id: str,
    sequence: int,
    stage: str,
) -> str:
    """把截图、XML、前台状态和候选写到忽略的本地目录并返回相对引用。"""

    try:
        relative = _write_page_evidence(
            root, evidence,
            operation_id=operation_id, sequence=sequence, stage=stage,
        )
    except OSError as error:
        raise records.RecordError("recovery_evidence_write_failed") from error
    if relative is None:
        raise records.RecordError("recovery_evidence_reference_invalid")
    directory = Path(root) / relative
    try:
        candidates = [
            {
                "candidate_id": candidate.candidate_id,
                "role": _candidate_role(candidate),
                "label": candidate.label,
                "bounds": list(candidate.bounds),
                "resource_id": candidate.resource_id,
                "class_name": candidate.class_name,
                "ambiguous": candidate.ambiguous,
            }
            for candidate in evidence.candidates
        ]
        _write_atomic(
            directory / "candidates.json",
            json.dumps(candidates, ensure_ascii=False, indent=2).encode("utf-8"),
        )
    except OSError as error:
        raise records.RecordError("recovery_evidence_write_failed") from error
    return relative


@dataclass(frozen=True)
class RecoveryOutcome:
    """报告一次恢复编排的最终页面、稳定原因和已执行动作。"""

    status: str
    page: PageState | None
    reason: str | None = None
    events: tuple[dict[str, Any], ...] = ()

    @property
    def recovered(self) -> bool:
        """指示页面已回到程序绑定的目标类型。"""

        return self.status == "recovered"


@dataclass
class UnreadRecovery:
    """在业务步骤失败后执行有界取证、计划校验和单步确认。"""

    ctx: RunContext
    actions: BossActions
    settings: Settings
    checkpoint: CheckpointStore
    evidence_root: Path
    budget: int = 2
    transport: Transport | None = None
    prompt_dir: str | Path | None = None
    attempts: int = 0
    action_count: int = 0
    evidence_count: int = 0
    events: list[dict[str, Any]] = field(default_factory=list)
    last_evidence_ref: str | None = None
    recovery_inflight: bool = False
    current_target: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        """校验预算并从最新断点恢复累计尝试、已执行动作和未决动作状态。"""

        if type(self.budget) is not int or self.budget <= 0:
            raise records.RecordError("recovery_budget_invalid")
        state = self.checkpoint.state
        if self.attempts == 0:
            self.attempts = int(state.get("recovery_attempts") or 0)
        if self.action_count == 0:
            self.action_count = int(state.get("recovery_actions_executed") or 0)
        self.recovery_inflight = bool(state.get("recovery_inflight"))
        self.current_target = state.get("target")

    def begin_target(self, target: ConversationRef | None) -> None:
        """只在目标变化时重置该目标的恢复预算，续接同一目标时保留累计状态。"""

        if target is None:
            return
        payload = target_payload(target)
        if payload != self.current_target:
            self.attempts = 0
            self.action_count = 0
            self.recovery_inflight = False
            self.current_target = payload
            self.checkpoint.update(
                "target_begin",
                target=payload,
                recovery_attempts=0,
                recovery_actions_executed=0,
                recovery_inflight=False,
                side_effect_state="not_started",
            )
        else:
            self.checkpoint.update(
                "target_begin",
                target=payload,
                recovery_attempts=self.attempts,
                recovery_actions_executed=self.action_count,
                recovery_inflight=self.recovery_inflight,
            )

    def summary(self) -> dict[str, Any]:
        """返回只含稳定页面类型、计数和证据引用的脱敏摘要。"""

        return {
            "attempts": self.attempts,
            "actions_executed": self.action_count,
            "evidence_captures": self.evidence_count,
            "events": list(self.events),
            "last_evidence_ref": self.last_evidence_ref,
            "budget": self.budget,
            "recovery_inflight": self.recovery_inflight,
        }

    def recover(
        self,
        *,
        expected_page: PageKind,
        target: ConversationRef | None,
        stage: str,
        reason: str,
        accepted_pages: tuple[PageKind, ...] | None = None,
    ) -> RecoveryOutcome:
        """循环取证并执行预算内单步恢复；每次动作后重新取证再复核目标页。"""

        accepted = tuple(accepted_pages or (expected_page,))
        self.begin_target(target)
        self.checkpoint.update(
            "recovery_started",
            target=target_payload(target),
            last_confirmed_action=reason,
            recovery_attempts=self.attempts,
            recovery_actions_executed=self.action_count,
            recovery_inflight=self.recovery_inflight,
        )
        while True:
            if self.ctx.remaining_seconds() <= 0:
                return self._pause("recovery_budget_exhausted", stage)
            if self.attempts > self.budget + _MAX_EXTRA_ATTEMPTS:
                return self._pause("recovery_attempt_budget_exhausted", stage)
            try:
                evidence = self.actions.capture_recovery_evidence(timeout_s=_timeout(self.ctx))
            except BossActionError as error:
                return self._pause("recovery_evidence_failed", stage, action_error=error)
            except records.RecordError as error:
                return self._pause(error.reason, stage)
            self.evidence_count += 1
            self.attempts += 1
            evidence_ref = save_evidence(
                self.evidence_root,
                evidence,
                operation_id=self.ctx.operation_id,
                sequence=self.evidence_count,
                stage=stage,
            )
            self.last_evidence_ref = evidence_ref
            event: dict[str, Any] = {
                "stage": stage,
                "page_kind": evidence.page.kind.value,
                "evidence_ref": evidence_ref,
                "attempt": self.attempts,
                "actions_before": self.action_count,
                "action_count": 0,
            }
            self.checkpoint.update(
                "recovery_evidence",
                target=target_payload(target),
                page_kind=evidence.page.kind.value,
                foreground_activity=evidence.page.activity,
                evidence_ref=evidence_ref,
                recovery_attempts=self.attempts,
                recovery_actions_executed=self.action_count,
                recovery_inflight=self.recovery_inflight,
            )
            if evidence.page.kind in accepted:
                event["final_status"] = "recovered_without_action"
                event["classification"] = "page_already_expected"
                self.events.append(event)
                self.recovery_inflight = False
                self.checkpoint.update(
                    "recovery_confirmed",
                    page_kind=evidence.page.kind.value,
                    final_status="recovered_without_action",
                    recovery_inflight=False,
                )
                return RecoveryOutcome("recovered", evidence.page, None, tuple(self.events))
            if evidence.page.kind != PageKind.DIALOG:
                event["classification"] = "unsupported_page"
                event["final_status"] = "stopped_page_unexpected"
                self.events.append(event)
                return self._pause("recovery_page_unexpected", stage, evidence=evidence)
            if self.recovery_inflight:
                event["classification"] = "previous_recovery_action_unresolved"
                event["final_status"] = "stopped_unknown_effect"
                self.events.append(event)
                return self._pause("recovery_action_unknown", stage, evidence=evidence)
            if self.action_count >= self.budget:
                event["classification"] = "recovery_budget_exhausted"
                event["final_status"] = "stopped_budget_exhausted"
                self.events.append(event)
                return self._pause("recovery_budget_exhausted", stage, evidence=evidence)

            plan, source, rejection = self._plan(evidence, expected_page)
            event["plan_source"] = source
            if plan is None:
                event["classification"] = rejection or "recovery_plan_rejected"
                event["final_status"] = "stopped_without_action"
                self.events.append(event)
                return self._pause(rejection or "recovery_plan_rejected", stage, evidence=evidence)
            candidate = next(
                (item for item in _dialog_scope_candidates(evidence)
                 if item.candidate_id == plan.candidate_id),
                None,
            )
            if candidate is None or candidate.ambiguous:
                event["classification"] = "candidate_ambiguous"
                event["final_status"] = "stopped_without_action"
                self.events.append(event)
                return self._pause("recovery_candidate_ambiguous", stage, evidence=evidence)
            event["classification"] = plan.anomaly
            event["candidate_id"] = candidate.candidate_id
            event["action"] = plan.recovery_intent
            self.checkpoint.update(
                "recovery_action",
                target=target_payload(target),
                page_kind=evidence.page.kind.value,
                evidence_ref=evidence_ref,
                last_confirmed_action=plan.recovery_intent,
                action_index=self.action_count + 1,
                recovery_action_index=self.action_count + 1,
                recovery_attempts=self.attempts,
                recovery_actions_executed=self.action_count,
                recovery_inflight=True,
            )
            try:
                result = self.actions.acknowledge_dialog(
                    candidate.candidate_id,
                    timeout_s=_timeout(self.ctx),
                    expected_label=candidate.label,
                )
            except BossActionError as error:
                event["action_error"] = error.reason
                event["effect_may_have_occurred"] = error.effect_may_have_occurred
                if error.effect_may_have_occurred:
                    self.action_count += 1
                    self.recovery_inflight = True
                    event["final_status"] = "stopped_unknown_effect"
                    event["action_count"] = 1
                    self.events.append(event)
                    self.checkpoint.update(
                        "recovery_after_action",
                        page_kind=evidence.page.kind.value,
                        action_index=self.action_count,
                        recovery_action_index=self.action_count,
                        recovery_actions_executed=self.action_count,
                        recovery_inflight=True,
                        side_effect_state="recovery_action_unknown",
                    )
                    return self._pause("recovery_action_unknown", stage, action_error=error)
                self.recovery_inflight = False
                if error.reason in {
                    "candidate_semantics_changed", "candidate_unsupported",
                    "candidate_ambiguous", "not_dialog_page",
                }:
                    event["final_status"] = "stopped_target_revalidation_failed"
                    self.events.append(event)
                    self.checkpoint.update(
                        "recovery_after_action",
                        page_kind=evidence.page.kind.value,
                        recovery_attempts=self.attempts,
                        recovery_actions_executed=self.action_count,
                        recovery_inflight=False,
                    )
                    return self._pause(error.reason, stage, action_error=error)
                event["final_status"] = "action_not_confirmed"
                self.events.append(event)
                self.checkpoint.update(
                    "recovery_after_action",
                    page_kind=evidence.page.kind.value,
                    recovery_attempts=self.attempts,
                    recovery_actions_executed=self.action_count,
                    recovery_inflight=False,
                )
                continue
            except records.RecordError as error:
                self.recovery_inflight = False
                event["final_status"] = "stopped_budget_exhausted"
                self.events.append(event)
                self.checkpoint.update(
                    "recovery_after_action",
                    recovery_attempts=self.attempts,
                    recovery_actions_executed=self.action_count,
                    recovery_inflight=False,
                )
                return self._pause(error.reason, stage)
            self.action_count += 1
            self.recovery_inflight = False
            event["action_count"] = 1
            event["result_page"] = result.page.kind.value
            event["final_status"] = "action_applied"
            self.events.append(event)
            self.checkpoint.update(
                "recovery_after_action",
                target=target_payload(target),
                page_kind=result.page.kind.value,
                evidence_ref=evidence_ref,
                last_confirmed_action=plan.recovery_intent,
                action_index=self.action_count,
                recovery_action_index=self.action_count,
                recovery_attempts=self.attempts,
                recovery_actions_executed=self.action_count,
                recovery_inflight=False,
                side_effect_state="recovery_action_applied",
            )
            # 不直接相信点击后的页面结论：下一轮重新采集截图/XML/前台证据，
            # 再从新证据确认弹窗是否消失、目标页是否可续接。

    def _plan(
        self, evidence: RecoveryEvidence, expected_page: PageKind
    ) -> tuple[UiRecoveryPlan | None, str | None, str | None]:
        """已知提醒的确认文案确定性处理，其余弹窗交给受限模型归类。"""

        dismiss_candidates = _dismiss_candidates(evidence)
        if len(dismiss_candidates) > 1:
            return None, "deterministic", "recovery_candidate_ambiguous"
        if (len(dismiss_candidates) == 1
                and dismiss_candidates[0].label in _KNOWN_ACKNOWLEDGMENT_LABELS):
            candidate = dismiss_candidates[0]
            if candidate.ambiguous:
                return None, "deterministic", "recovery_candidate_ambiguous"
            return (
                UiRecoveryPlan(
                    anomaly="blocking_dialog",
                    candidate_id=candidate.candidate_id,
                    recovery_intent="dismiss_dialog",
                ),
                "deterministic",
                None,
            )
        return self._model_plan(evidence, expected_page)

    def _prompt_path(self) -> Path:
        """按调用方覆盖目录或默认外置提示词目录定位 UI 恢复提示词。"""

        if self.prompt_dir:
            return Path(self.prompt_dir) / "ui_recovery" / "system.md"
        return _PROMPT_DIRECTORY / "ui_recovery" / "system.md"

    def _model_plan(
        self, evidence: RecoveryEvidence, expected_page: PageKind
    ) -> tuple[UiRecoveryPlan | None, str | None, str | None]:
        """调用视觉/语义模型分类提醒页，并只接受程序绑定的关闭/知悉候选。"""

        candidates = _request_candidates(evidence)
        if not candidates:
            return None, "model", "recovery_no_candidates"
        prompt = validate_prompt_file(self._prompt_path())
        if not prompt.valid:
            return None, "model", prompt.error_code or "recovery_prompt_invalid"
        request = UiRecoveryRequest(
            contract_version="ui_recovery.v1",
            prompt_version=prompt.version,
            expected_page=_page_kind(expected_page),
            observed_page=_page_kind(evidence.page.kind),
            candidates=candidates,
            allowed_recovery_intents=["dismiss_dialog", "stop"],
            visual_evidence_supplied=bool(evidence.screenshot),
        )
        call: JsonCallResult = request_json(
            self.settings,
            prompt.text or "",
            request,
            response_schema=UiRecoveryPlan,
            transport=self.transport,
            image_png=evidence.screenshot,
        )
        if call.error_code:
            return None, "model", "recovery_model_failed"
        try:
            plan = UiRecoveryPlan.model_validate(call.value)
            validate_ui_recovery_plan(plan, request)
        except (ValidationError, ValueError, TypeError):
            return None, "model", "recovery_plan_rejected"
        if plan.recovery_intent == "stop":
            return None, "model", "recovery_plan_no_action"
        if plan.anomaly != "blocking_dialog":
            return None, "model", "recovery_anomaly_intent_mismatch"
        candidate = next(
            (item for item in _dialog_scope_candidates(evidence)
             if item.candidate_id == plan.candidate_id),
            None,
        )
        if candidate is None or candidate.ambiguous:
            return None, "model", "recovery_candidate_ambiguous"
        if not is_dismiss_label(candidate.label):
            # “确定/确认删除”等未绑定关闭或知悉语义的控件即使唯一也不能点击。
            return None, "model", "recovery_semantics_unsupported"
        return plan, "model", None

    def device_failure_plan(
        self, evidence: RecoveryEvidence, *, stage: str, reason: str,
    ) -> tuple[str | None, str | None]:
        """为已确认无副作用的设备失败请求一次白名单恢复动作。"""

        prompt = validate_prompt_file(self._prompt_path())
        if not prompt.valid:
            return None, "recovery_prompt_invalid"
        request = DeviceRecoveryRequest(
            contract_version="device_recovery.v1",
            prompt_version=prompt.version,
            stage=stage,
            failure_reason=reason,
            allowed_actions=["wait_reread", "retry_same", "stop"],
            observed_page=_page_kind(evidence.page.kind),
            visual_evidence_supplied=bool(evidence.screenshot),
        )
        call: JsonCallResult = request_json(
            self.settings, prompt.text or "", request,
            response_schema=DeviceRecoveryPlan,
            transport=self.transport, image_png=evidence.screenshot,
        )
        if call.error_code:
            return None, "recovery_model_failed"
        try:
            plan = DeviceRecoveryPlan.model_validate(call.value)
        except (ValidationError, ValueError, TypeError):
            return None, "recovery_plan_rejected"
        if plan.action not in request.allowed_actions:
            return None, "recovery_action_not_allowed"
        if plan.action == "stop":
            return None, "recovery_plan_no_action"
        return plan.action, None

    def _pause(
        self,
        reason: str,
        stage: str,
        *,
        evidence: RecoveryEvidence | None = None,
        action_error: BossActionError | None = None,
    ) -> RecoveryOutcome:
        """记录暂停原因并保留现场，不继续执行任何输入或发送动作。"""

        self.checkpoint.update(
            "recovery_paused",
            page_kind=evidence.page.kind.value if evidence else None,
            foreground_activity=evidence.page.activity if evidence else None,
            evidence_ref=self.last_evidence_ref,
            pause_reason=reason,
            final_status="paused",
            recovery_attempts=self.attempts,
            recovery_actions_executed=self.action_count,
            recovery_inflight=self.recovery_inflight,
        )
        page = evidence.page if evidence else (
            action_error.page if action_error else None
        )
        return RecoveryOutcome("paused", page, reason, tuple(self.events))


__all__ = ["RecoveryOutcome", "UnreadRecovery", "save_evidence"]
