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
)
from actions.boss.messages import ConversationRef
from config.settings import Settings
from llm.client import JsonCallResult, Transport, request_json
from llm.preflight import validate_prompt_file
from llm.schemas import (
    UiRecoveryCandidate,
    UiRecoveryPlan,
    UiRecoveryRequest,
    validate_ui_recovery_plan,
)
from workflows import records
from workflows.context import RunContext

from .checkpoint import CheckpointStore, target_payload

_PROMPT_DIRECTORY = Path(__file__).resolve().parents[2] / "llm" / "prompts"
_ACKNOWLEDGMENT_LABELS = ("知道了", "我知道了")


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
    if label in _ACKNOWLEDGMENT_LABELS:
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
    """把当前 XML 候选绑定为有界、可复现 ID 的 LLM 请求项。"""

    candidates: list[UiRecoveryCandidate] = []
    for candidate in evidence.candidates[:24]:
        if candidate.ambiguous:
            continue
        candidates.append(UiRecoveryCandidate(
            candidate_id=candidate.candidate_id,
            role=_candidate_role(candidate),
            label=candidate.label,
        ))
    return candidates


def _acknowledgment_candidates(evidence: RecoveryEvidence) -> list[ClickableCandidate]:
    """返回当前采集中可确认的“知道了”候选，包含重叠歧义项。"""

    return [
        candidate for candidate in evidence.candidates
        if candidate.label in _ACKNOWLEDGMENT_LABELS
    ]


def _write_atomic(path: Path, data: bytes) -> None:
    """原子写入本地证据，避免进程中断留下半个文件。"""

    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    temporary.replace(path)


def save_evidence(
    root: str | Path,
    evidence: RecoveryEvidence,
    *,
    operation_id: str,
    sequence: int,
    stage: str,
) -> str:
    """把截图、XML、前台状态和候选写到忽略的本地目录并返回相对引用。"""

    safe_operation = "".join(
        character for character in operation_id if character.isalnum() or character in "-_"
    )
    safe_stage = "".join(
        character for character in stage if character.isalnum() or character in "-_"
    )
    if not safe_operation or not safe_stage:
        raise records.RecordError("recovery_evidence_reference_invalid")
    relative = f"{safe_operation}/{sequence:03d}-{safe_stage}"
    directory = Path(root) / relative
    try:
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

    def __post_init__(self) -> None:
        """拒绝不能产生有效恢复动作的预算配置。"""

        if type(self.budget) is not int or self.budget <= 0:
            raise records.RecordError("recovery_budget_invalid")

    def summary(self) -> dict[str, Any]:
        """返回只含稳定页面类型、动作计数和证据引用的脱敏摘要。"""

        return {
            "attempts": self.attempts,
            "actions_executed": self.action_count,
            "evidence_captures": self.evidence_count,
            "events": list(self.events),
            "last_evidence_ref": self.last_evidence_ref,
            "budget": self.budget,
        }

    def recover(
        self,
        *,
        expected_page: PageKind,
        target: ConversationRef | None,
        stage: str,
        reason: str,
    ) -> RecoveryOutcome:
        """循环取证并最多执行预算内的单步恢复，页面匹配后交回业务步骤。"""

        self.checkpoint.update(
            "recovery_started",
            target=target_payload(target),
            page_kind=None,
            pause_reason=None,
            last_confirmed_action=reason,
        )
        while self.attempts < self.budget:
            if self.ctx.remaining_seconds() <= 0:
                return self._pause("recovery_budget_exhausted", stage)
            try:
                evidence = self.actions.capture_recovery_evidence(timeout_s=_timeout(self.ctx))
            except BossActionError as error:
                return self._pause("recovery_evidence_failed", stage, action_error=error)
            except records.RecordError as error:
                return self._pause(error.reason, stage)
            self.evidence_count += 1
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
                "action_count": 0,
            }
            self.checkpoint.update(
                "recovery_evidence",
                target=target_payload(target),
                page_kind=evidence.page.kind.value,
                foreground_activity=evidence.page.activity,
                evidence_ref=evidence_ref,
                pause_reason=None,
            )
            if evidence.page.kind == expected_page:
                event["final_status"] = "recovered_without_action"
                event["classification"] = "page_already_expected"
                self.events.append(event)
                self.checkpoint.update(
                    "recovery_confirmed",
                    page_kind=evidence.page.kind.value,
                    final_status="recovered_without_action",
                )
                return RecoveryOutcome("recovered", evidence.page, None, tuple(self.events))
            if evidence.page.kind != PageKind.DIALOG:
                event["classification"] = "unsupported_page"
                event["final_status"] = "stopped_page_unexpected"
                self.events.append(event)
                return self._pause("recovery_page_unexpected", stage, evidence=evidence)

            plan, source, rejection = self._plan(evidence, expected_page)
            event["plan_source"] = source
            if plan is None:
                event["classification"] = rejection or "recovery_plan_rejected"
                event["final_status"] = "stopped_without_action"
                self.events.append(event)
                return self._pause(rejection or "recovery_plan_rejected", stage, evidence=evidence)
            candidate = next(
                (item for item in evidence.candidates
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
                pause_reason=None,
            )
            self.attempts += 1
            self.action_count += 1
            event["action_count"] = 1
            try:
                result = self.actions.acknowledge_dialog(
                    candidate.candidate_id, timeout_s=_timeout(self.ctx)
                )
            except BossActionError as error:
                event["action_error"] = error.reason
                event["effect_may_have_occurred"] = error.effect_may_have_occurred
                if error.effect_may_have_occurred:
                    event["final_status"] = "stopped_unknown_effect"
                    self.events.append(event)
                    return self._pause("recovery_action_unknown", stage, action_error=error)
                event["final_status"] = "action_not_confirmed"
                self.events.append(event)
                continue
            except records.RecordError as error:
                event["final_status"] = "stopped_budget_exhausted"
                self.events.append(event)
                return self._pause(error.reason, stage)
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
                pause_reason=None,
            )
            if result.page.kind == expected_page:
                self.checkpoint.update(
                    "recovery_confirmed",
                    target=target_payload(target),
                    page_kind=result.page.kind.value,
                    final_status="recovered_after_action",
                )
                return RecoveryOutcome("recovered", result.page, None, tuple(self.events))
        return self._pause("recovery_budget_exhausted", stage)

    def _plan(
        self, evidence: RecoveryEvidence, expected_page: PageKind
    ) -> tuple[UiRecoveryPlan | None, str | None, str | None]:
        """优先使用确定性唯一确认候选，无法确定时才调用受限模型。"""

        acknowledgments = _acknowledgment_candidates(evidence)
        if len(acknowledgments) > 1:
            return None, "deterministic", "recovery_candidate_ambiguous"
        if len(acknowledgments) == 1:
            candidate = acknowledgments[0]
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

    def _model_plan(
        self, evidence: RecoveryEvidence, expected_page: PageKind
    ) -> tuple[UiRecoveryPlan | None, str | None, str | None]:
        """调用视觉/语义模型生成计划，并在程序侧完成候选和意图绑定。"""

        candidates = _request_candidates(evidence)
        if not candidates:
            return None, "model", "recovery_no_candidates"
        prompt_path = (
            Path(self.prompt_dir) / "ui_recovery" / "system.md"
            if self.prompt_dir else _PROMPT_DIRECTORY / "ui_recovery" / "system.md"
        )
        prompt = validate_prompt_file(prompt_path)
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
        if plan.recovery_intent != "dismiss_dialog":
            return None, "model", "recovery_intent_unsupported"
        candidate = next(
            (item for item in evidence.candidates if item.candidate_id == plan.candidate_id),
            None,
        )
        if candidate is None or candidate.ambiguous:
            return None, "model", "recovery_candidate_ambiguous"
        if candidate.label not in _ACKNOWLEDGMENT_LABELS:
            return None, "model", "recovery_intent_unbound"
        return plan, "model", None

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
        )
        page = evidence.page if evidence else (
            action_error.page if action_error else None
        )
        return RecoveryOutcome("paused", page, reason, tuple(self.events))


__all__ = ["RecoveryOutcome", "UnreadRecovery", "save_evidence"]
