"""把同一采集的截图、XML 与前台证据送入受限视觉审核，供图节点判定动作。

本模块只负责：按真实动作阶段采集配对帧、把页面事实映射为 ``ForegroundFacts``、
构建并执行 ``llm.visual_review`` 请求，以及把结果收敛为 execute/skip/hold。
它不直接点击手机、不写业务库、不授权发送；动作执行与去重仍由工作流节点负责。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from actions.boss.messages import ConversationRef
from actions.boss.types import PageKind, PageState, RecoveryEvidence
from config.settings import Settings
from llm.visual_review import (
    FrameInput,
    ForegroundFacts,
    TargetFacts,
    VisualAction,
    VisualReviewRequest,
    VisualReviewResult,
    build_visual_request,
    review_visual,
)
from workflows import records

from .unread_recovery import save_evidence


_BOSS_FOREGROUND_PAGE = {
    PageKind.HOME: "home",
    PageKind.JOBS: "jobs",
    PageKind.JOB_DETAIL: "job_detail",
    PageKind.MESSAGES: "messages",
    PageKind.CHAT: "chat",
    PageKind.DIALOG: "dialog",
    PageKind.LOGIN: "login",
}


def foreground_page(kind: PageKind) -> str:
    """把动作层页面枚举映射为视觉合同允许的前台页面类型。"""

    return _BOSS_FOREGROUND_PAGE.get(kind, "unknown")


def target_facts(ref: ConversationRef | None) -> TargetFacts | None:
    """从已核对的会话身份构造视觉审核目标；缺少全部证据字段时不猜测。"""

    if ref is None:
        return None
    values: dict[str, str] = {}
    if ref.contact:
        values["contact"] = ref.contact
    if ref.company:
        values["company"] = ref.company
    if ref.job:
        values["job"] = ref.job
    if ref.stable_id:
        values["conversation_ref"] = ref.stable_id
    if not values:
        return None
    return TargetFacts(**values)


def foreground_facts(page: PageState, *, expected_package: str) -> ForegroundFacts:
    """按设备核验的前台包构造逐帧事实；包缺失或非目标包时标记未核验。"""

    verified = bool(page.package) and page.package == expected_package
    return ForegroundFacts(
        page=foreground_page(page.kind),  # type: ignore[arg-type]
        package=page.package if verified else page.package,
        capture_verified=verified,
    )


@dataclass
class VisualEvidenceStore:
    """按操作序列保存审核证据，并向图节点提供只含相对引用的帧输入。"""

    root: Path
    operation_id: str
    sequence: int = 0
    refs: list[str] = field(default_factory=list)

    def next_sequence(self) -> int:
        """递增本运行内的证据序号，使同一阶段的多次取证可区分。"""

        self.sequence += 1
        return self.sequence

    def save(self, evidence: RecoveryEvidence, stage: str) -> str:
        """保存配对截图/XML/前台证据并返回忽略目录内的相对引用。"""

        reference = save_evidence(
            self.root,
            evidence,
            operation_id=self.operation_id,
            sequence=self.next_sequence(),
            stage=stage,
        )
        self.refs.append(reference)
        return reference


@dataclass(frozen=True)
class CapturedFrame:
    """携带已保存证据的帧输入与其页面事实，供构建请求使用。"""

    input: FrameInput
    page: PageState
    reference: str


def capture_frame(
    *,
    store: VisualEvidenceStore,
    actions: Any,
    timeout_s: float,
    role: str,
    caption: str,
    stage: str,
    expected_package: str,
) -> CapturedFrame:
    """采集一帧当前页面、原始 XML 与截图，并构造视觉审核帧输入。"""

    evidence: RecoveryEvidence = actions.capture_recovery_evidence(timeout_s=timeout_s)
    if not evidence.screenshot:
        raise records.RecordError("visual_frame_image_unavailable")
    reference = store.save(evidence, stage)
    page = evidence.page
    facts = foreground_facts(page, expected_package=expected_package)
    order = {"current": 1, "before": 1, "action": 1, "after": 1}
    # 帧序号由阶段角色顺序决定；单帧阶段恒为 f1，双帧阶段由调用方按序提供。
    frame_id = "f1"
    if role == "after":
        frame_id = "f2"
    elif role == "action":
        frame_id = "f2"
    return CapturedFrame(
        input=FrameInput(
            frame_id=frame_id,  # type: ignore[arg-type]
            role=role,  # type: ignore[arg-type]
            caption=caption,
            source_ref=reference,
            png=evidence.screenshot,
            foreground=facts,
        ),
        page=page,
        reference=reference,
    )


def _ordered_frames(frames: list[CapturedFrame]) -> list[FrameInput]:
    """按调用方给的阶段顺序重排帧序号，保证 f1/f2/f3 与实际角色一致。"""

    ordered: list[FrameInput] = []
    for index, frame in enumerate(frames, start=1):
        ordered.append(FrameInput(
            frame_id=f"f{index}",  # type: ignore[arg-type]
            role=frame.input.role,
            caption=frame.input.caption,
            source_ref=frame.input.source_ref,
            png=frame.input.png,
            foreground=frame.input.foreground,
            crop=frame.input.crop,
            masks=frame.input.masks,
        ))
    return ordered


def review_stage(
    *,
    settings: Settings,
    review_point: str,
    stage: str,
    frames: list[CapturedFrame],
    expected_package: str,
    capture_ref: str,
    target: ConversationRef | None,
    transport: Any = None,
    prompt_dir: str | Path | None = None,
    goal: str | None = None,
) -> VisualReviewResult:
    """构建受限请求并调用视觉审核；返回 execute/skip/hold 的脱敏结果。"""

    inputs = _ordered_frames(frames)
    try:
        request: VisualReviewRequest = build_visual_request(
            review_point,  # type: ignore[arg-type]
            stage,
            inputs,
            capture_ref=capture_ref,
            expected_package=expected_package,
            target=target_facts(target),
            goal=goal,
        )
    except ValueError:
        return VisualReviewResult("input_invalid", reason="visual_request_invalid")
    return review_visual(
        settings,
        request,
        inputs,
        transport=transport,
        prompt_dir=prompt_dir,
    )


def action_authorized(result: VisualReviewResult) -> VisualAction:
    """把审核结果收敛为业务图动作：执行一次、跳过或保持现场。"""

    return result.action


__all__ = [
    "CapturedFrame",
    "VisualEvidenceStore",
    "action_authorized",
    "capture_frame",
    "foreground_facts",
    "foreground_page",
    "review_stage",
    "target_facts",
]
