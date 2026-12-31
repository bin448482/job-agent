"""编排未读工作流异常取证、已知防骗弹窗精确恢复、受限计划和单步确认。"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from actions.boss import (
    ANTI_FRAUD_VISUAL_CANDIDATE_ID,
    BossActionError,
    BossActions,
    ClickableCandidate,
    PageKind,
    PageState,
    RecoveryEvidence,
    anti_fraud_info_dialog,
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
_MAX_EXTRA_ATTEMPTS = 2
# 只读 XML 采集失败/空层级时允许进入已知弹窗恢复的稳定动作错误码；其它错误保持原合同。
MODAL_RECOVERY_ERROR_REASONS = frozenset({"invalid_output", "command_failed", "empty_ui"})
_STALE_ANTI_FRAUD_MARKERS = frozenset({
    "anti_fraud_info_dialog", "anti_fraud_info_ambiguous",
    "empty_hierarchy", "visual_only", "visual_restored",
})


def _page_confirms_restore(page: PageState | None) -> bool:
    """判断页面是否已真正离开防骗弹窗并恢复到普通聊天页或消息列表。"""

    return (
        isinstance(page, PageState)
        and page.kind in {PageKind.CHAT, PageKind.MESSAGES}
        and not (_STALE_ANTI_FRAUD_MARKERS & set(page.markers))
    )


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
    anti_fraud_dismissed: bool = False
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
        self.anti_fraud_dismissed = bool(state.get("anti_fraud_modal_dismissed"))
        self.current_target = state.get("target")

    def mark_anti_fraud_recovered(
        self, page: PageState | None = None, *, verified: bool = False,
    ) -> bool:
        """仅在确认真正离开防骗弹窗并恢复到聊天/消息页后清除已关闭标记。

        仍停留防骗弹窗、标题缺失/歧义页、空层级、仅截图标记或其它页面时保持
        ``anti_fraud_dismissed=True``，避免跨进程或重读后重复执行关闭动作。
        """

        if not self.anti_fraud_dismissed:
            return False
        if not verified and not _page_confirms_restore(page):
            return False
        self.anti_fraud_dismissed = False
        self.checkpoint.update(
            "recovery_confirmed",
            anti_fraud_modal_dismissed=False,
            recovery_inflight=False,
        )
        return True

    def begin_target(self, target: ConversationRef | None) -> None:
        """只在目标变化时重置该目标的恢复预算，续接同一目标时保留累计状态。"""

        if target is None:
            return
        payload = target_payload(target)
        if payload != self.current_target:
            self.attempts = 0
            self.action_count = 0
            self.recovery_inflight = False
            self.anti_fraud_dismissed = False
            self.current_target = payload
            self.checkpoint.update(
                "target_begin",
                target=payload,
                recovery_attempts=0,
                recovery_actions_executed=0,
                recovery_inflight=False,
                anti_fraud_modal_dismissed=False,
                side_effect_state="not_started",
            )
        else:
            self.checkpoint.update(
                "target_begin",
                target=payload,
                recovery_attempts=self.attempts,
                recovery_actions_executed=self.action_count,
                recovery_inflight=self.recovery_inflight,
                anti_fraud_modal_dismissed=self.anti_fraud_dismissed,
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
            "anti_fraud_modal_dismissed": self.anti_fraud_dismissed,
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
            visual_only = not isinstance(evidence.ui_xml, str) or not evidence.ui_xml.strip()
            if visual_only:
                plan, rejection = self._visual_modal_plan(evidence, expected_page)
                event["plan_source"] = "visual"
                if plan is None:
                    event["classification"] = rejection or "recovery_anti_fraud_not_confirmed"
                    event["final_status"] = "stopped_without_action"
                    self.events.append(event)
                    return self._pause(
                        rejection or "recovery_anti_fraud_not_confirmed", stage,
                        evidence=evidence,
                    )
                if plan.anomaly == "page_restored":
                    if not self.anti_fraud_dismissed:
                        event["classification"] = "visual_page_restored_without_known_modal"
                        event["final_status"] = "stopped_without_action"
                        self.events.append(event)
                        return self._pause("recovery_xml_unavailable", stage, evidence=evidence)
                    restored_kind = (
                        PageKind.CHAT
                        if (evidence.page.activity or "").endswith("ChatRoomActivity")
                        else PageKind.MESSAGES
                    )
                    if restored_kind not in accepted:
                        event["classification"] = "unexpected_page_visual"
                        event["final_status"] = "stopped_page_unexpected"
                        self.events.append(event)
                        return self._pause("recovery_page_unexpected", stage, evidence=evidence)
                    restored_page = PageState(
                        restored_kind, evidence.page.package, evidence.page.activity,
                        ("visual_restored",),
                    )
                    event["classification"] = "page_restored_visual"
                    event["final_status"] = "recovered_without_action"
                    self.events.append(event)
                    self.recovery_inflight = False
                    self.checkpoint.update(
                        "recovery_confirmed",
                        page_kind=restored_kind.value,
                        final_status="recovered_without_action",
                        recovery_inflight=False,
                        anti_fraud_modal_dismissed=self.anti_fraud_dismissed,
                    )
                    return RecoveryOutcome("recovered", restored_page, None, tuple(self.events))
                # 视觉合同已确认精确防骗弹窗：只允许下述固定安全关闭动作。
            else:
                if evidence.page.kind in accepted and _page_confirms_restore(evidence.page):
                    event["final_status"] = "recovered_without_action"
                    event["classification"] = "page_already_expected"
                    self.events.append(event)
                    self.recovery_inflight = False
                    self.anti_fraud_dismissed = False
                    self.checkpoint.update(
                        "recovery_confirmed",
                        page_kind=evidence.page.kind.value,
                        final_status="recovered_without_action",
                        recovery_inflight=False,
                        anti_fraud_modal_dismissed=False,
                    )
                    return RecoveryOutcome("recovered", evidence.page, None, tuple(self.events))
                if evidence.page.kind != PageKind.DIALOG:
                    event["classification"] = "unsupported_page"
                    event["final_status"] = "stopped_page_unexpected"
                    self.events.append(event)
                    return self._pause("recovery_page_unexpected", stage, evidence=evidence)
                plan, rejection, expected_label, candidate_id = self._plan(evidence)
                event["plan_source"] = "xml"
                if plan is None:
                    event["classification"] = rejection or "recovery_plan_rejected"
                    event["final_status"] = "stopped_without_action"
                    self.events.append(event)
                    return self._pause(
                        rejection or "recovery_plan_rejected", stage, evidence=evidence,
                    )
            if self.recovery_inflight:
                event["classification"] = "previous_recovery_action_unresolved"
                event["final_status"] = "stopped_unknown_effect"
                self.events.append(event)
                return self._pause("recovery_action_unknown", stage, evidence=evidence)
            if self.anti_fraud_dismissed:
                event["classification"] = "anti_fraud_modal_close_unverified"
                event["final_status"] = "stopped_without_action"
                self.events.append(event)
                return self._pause(
                    "anti_fraud_modal_close_unverified", stage, evidence=evidence,
                )
            if self.action_count >= self.budget:
                event["classification"] = "recovery_budget_exhausted"
                event["final_status"] = "stopped_budget_exhausted"
                self.events.append(event)
                return self._pause("recovery_budget_exhausted", stage, evidence=evidence)

            event["classification"] = plan.anomaly
            event["surface"] = "anti_fraud_info"
            event["action"] = plan.recovery_intent
            if not visual_only:
                event["candidate_id"] = candidate_id
            self.anti_fraud_dismissed = True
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
                anti_fraud_modal_dismissed=True,
            )
            try:
                if visual_only:
                    result = self.actions.dismiss_anti_fraud_visual(
                        timeout_s=_timeout(self.ctx),
                    )
                else:
                    result = self.actions.acknowledge_dialog(
                        candidate_id,
                        timeout_s=_timeout(self.ctx),
                        expected_label=expected_label,
                        expected_surface="anti_fraud_info",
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
        self, evidence: RecoveryEvidence,
    ) -> tuple[UiRecoveryPlan | None, str | None, str | None, str | None]:
        """XML 路径只接受精确防骗弹窗与唯一程序绑定关闭候选，其它弹窗拒绝。"""

        try:
            root = ET.fromstring(evidence.ui_xml)
        except ET.ParseError:
            return None, "recovery_xml_invalid", None, None
        dialog = anti_fraud_info_dialog(root)
        if dialog.status == "absent":
            return None, "recovery_unknown_dialog", None, None
        if dialog.status != "ready" or dialog.dismiss_bounds is None:
            return None, "recovery_anti_fraud_ambiguous", None, None
        candidates = [
            item for item in dialog_candidates(evidence.ui_xml)
            if not item.ambiguous and item.bounds == dialog.dismiss_bounds
        ]
        if len(candidates) != 1:
            return None, "recovery_candidate_ambiguous", None, None
        candidate = candidates[0]
        return (
            UiRecoveryPlan(
                anomaly="anti_fraud_info_dialog",
                candidate_id=candidate.candidate_id,
                recovery_intent="dismiss_dialog",
            ),
            None,
            dialog.dismiss_label,
            candidate.candidate_id,
        )

    def _prompt_path(self) -> Path:
        """按调用方覆盖目录或默认外置提示词目录定位 UI 恢复提示词。"""

        if self.prompt_dir:
            return Path(self.prompt_dir) / "ui_recovery" / "system.md"
        return _PROMPT_DIRECTORY / "ui_recovery" / "system.md"

    def _visual_modal_plan(
        self, evidence: RecoveryEvidence, expected_page: PageKind,
    ) -> tuple[UiRecoveryPlan | None, str | None]:
        """截图路径只允许模型确认精确防骗弹窗或关闭后的正常页面。

        请求只提供一个程序绑定的固定关闭候选；模型输出 ``anti_fraud_info_dialog``
        才能触发一次固定安全关闭，输出 ``page_restored`` 只能在该弹窗已经执行过
        关闭后确认页面恢复。任何其它异常、缺失、相似文案或未知弹窗均返回稳定
        拒绝原因且零动作。
        """

        if not evidence.screenshot:
            return None, "recovery_visual_unavailable"
        prompt = validate_prompt_file(self._prompt_path())
        if not prompt.valid:
            return None, prompt.error_code or "recovery_prompt_invalid"
        request = UiRecoveryRequest(
            contract_version="ui_recovery.v1",
            prompt_version=prompt.version,
            expected_page=_page_kind(expected_page),
            observed_page=_page_kind(evidence.page.kind),
            candidates=[UiRecoveryCandidate(
                candidate_id=ANTI_FRAUD_VISUAL_CANDIDATE_ID,
                role="dialog_dismiss",
                label="知道了",
            )],
            allowed_recovery_intents=["dismiss_dialog", "stop"],
            visual_evidence_supplied=True,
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
            return None, "recovery_model_failed"
        try:
            plan = UiRecoveryPlan.model_validate(call.value)
            validate_ui_recovery_plan(plan, request)
        except (ValidationError, ValueError, TypeError):
            return None, "recovery_plan_rejected"
        if plan.anomaly == "page_restored":
            return plan, None
        if (
            plan.anomaly != "anti_fraud_info_dialog"
            or plan.recovery_intent != "dismiss_dialog"
            or plan.candidate_id != ANTI_FRAUD_VISUAL_CANDIDATE_ID
        ):
            return None, "recovery_anti_fraud_not_confirmed"
        return plan, None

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
