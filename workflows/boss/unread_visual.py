"""把同一采集的截图、XML 与前台证据送入受限视觉审核，供图节点判定动作。

本模块只负责：按真实动作阶段采集配对帧、把页面事实映射为 ``ForegroundFacts``、
构建并执行 ``llm.visual_review`` 请求，以及把结果收敛为 execute/skip/hold。
它不直接点击手机、不写业务库、不授权发送；动作执行与去重仍由工作流节点负责。
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from actions.boss.messages import ConversationRef
from actions.boss.types import PageKind, PageState, RecoveryEvidence
from config.settings import Settings
from llm.visual_review import (
    FrameInput,
    ForegroundFacts,
    TargetFacts,
    TopEntryState,
    VisualReviewRequest,
    VisualReviewResult,
    build_visual_request,
    review_spec,
    review_visual,
    top_entry_states,
)
from workflows import records

from .unread_recovery import save_evidence


def png_dimensions(png: bytes) -> tuple[int, int] | None:
    """从 PNG 的 IHDR 头读取像素宽高；格式不符时返回 None，不抛图像解析异常。"""

    if not isinstance(png, bytes) or not png.startswith(b"\x89PNG\r\n\x1a\n") or len(png) < 24:
        return None
    if png[12:16] != b"IHDR":
        return None
    width, height = struct.unpack_from(">II", png, 16)
    if width <= 0 or height <= 0:
        return None
    return width, height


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

    def __post_init__(self) -> None:
        """从同一 operation 的既有证据目录续接序号，避免重启覆盖旧截图。"""

        self.sequence = max(self.sequence, self._existing_sequence())

    def _existing_sequence(self) -> int:
        """扫描忽略目录中本 operation 的最大证据序号。"""

        directory = Path(self.root) / "".join(
            character for character in self.operation_id
            if character.isalnum() or character in "-_"
        )
        if not directory.is_dir():
            return 0
        highest = 0
        for child in directory.iterdir():
            prefix = child.name.split("-", 1)[0]
            if child.is_dir() and prefix.isdigit():
                highest = max(highest, int(prefix))
        return highest

    def latest_reference(self, stage: str) -> str | None:
        """返回本 operation 下指定阶段的最高序号证据相对引用。"""

        safe_operation = "".join(
            character for character in self.operation_id
            if character.isalnum() or character in "-_"
        )
        root = Path(self.root) / safe_operation
        if not root.is_dir():
            return None
        matches = sorted(
            (
                (int(child.name.split("-", 1)[0]), child.name)
                for child in root.iterdir()
                if child.is_dir()
                and child.name.endswith(f"-{stage}")
                and child.name.split("-", 1)[0].isdigit()
            ),
            reverse=True,
        )
        return f"{safe_operation}/{matches[0][1]}" if matches else None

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

    def load_frame(
        self, reference: str, *, role: str, caption: str, expected_package: str,
    ) -> CapturedFrame:
        """按相对引用取回此前保存的截图、原始 XML 和前台事实，供重启后的前后帧审核。"""

        directory = Path(self.root) / reference
        png = (directory / "screen.png").read_bytes()
        foreground = json.loads((directory / "foreground.json").read_text(encoding="utf-8"))
        xml_path = directory / "ui.xml"
        ui_xml = xml_path.read_text(encoding="utf-8") if xml_path.is_file() else None
        try:
            kind = PageKind(str(foreground.get("page_kind") or "unknown"))
        except ValueError:
            kind = PageKind.UNKNOWN
        page = PageState(
            kind=kind,
            package=foreground.get("package"),
            activity=foreground.get("activity"),
        )
        return CapturedFrame(
            input=FrameInput(
                frame_id="f1",  # type: ignore[arg-type]
                role=role,  # type: ignore[arg-type]
                caption=caption,
                source_ref=reference,
                png=png,
                foreground=foreground_facts(page, expected_package=expected_package),
            ),
            page=page,
            reference=reference,
            ui_xml=ui_xml,
            dimensions=png_dimensions(png),
        )


@dataclass(frozen=True)
class CapturedFrame:
    """携带已保存证据的帧输入、页面事实、原始 XML 与截图尺寸，供复用前核对。"""

    input: FrameInput
    page: PageState
    reference: str
    ui_xml: str | None = None
    dimensions: tuple[int, int] | None = None


def frame_from_evidence(
    *,
    store: VisualEvidenceStore,
    evidence: RecoveryEvidence,
    role: str,
    caption: str,
    stage: str,
    expected_package: str,
) -> CapturedFrame:
    """把已采集的配对证据存入证据库并构帧，省去一次重复设备采集。"""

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
        ui_xml=evidence.ui_xml,
        dimensions=png_dimensions(evidence.screenshot),
    )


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
    return frame_from_evidence(
        store=store, evidence=evidence, role=role, caption=caption,
        stage=stage, expected_package=expected_package,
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
    observer: Any = None,
) -> VisualReviewResult:
    """构建受限请求并调用视觉审核；返回 execute/skip/hold 的脱敏结果。

    身份要求为假的审核点（打开聊天、采集上下文、文本回复）只观察页面与控件，
    因此不把列表行身份传给模型，避免聊天页联系人/公司/职位展示差异被误判为错会话。
    """

    inputs = _ordered_frames(frames)
    try:
        spec = review_spec(review_point)  # type: ignore[arg-type]
        request: VisualReviewRequest = build_visual_request(
            review_point,  # type: ignore[arg-type]
            stage,
            inputs,
            capture_ref=capture_ref,
            expected_package=expected_package,
            target=target_facts(target) if spec.identity_required else None,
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
        observer=observer,
    )


@dataclass(frozen=True)
class TopEntryReview:
    """一次联合审核的脱敏结果：整体审核结论加三入口独立状态。"""

    result: VisualReviewResult
    entries: tuple[TopEntryState, ...] = ()


def review_top_entries(
    *,
    settings: Settings,
    frames: list[CapturedFrame],
    expected_package: str,
    capture_ref: str,
    target: ConversationRef | None,
    transport: Any = None,
    prompt_dir: str | Path | None = None,
    observer: Any = None,
    model: str | None = None,
) -> TopEntryReview:
    """对同一聊天帧做一次顶部三入口联合审核，返回三入口独立可路由状态。

    只构建并发出一次 ``unread_top_entries/entry_check`` 视觉请求；审核失败、schema
    不符或身份/前台不一致时 ``entries`` 为空，调用方据此把三入口全部视为未知，不放行
    任何点击。该函数只读模型，不点击、不写库、不分配证据序号。
    """

    inputs = _ordered_frames(frames)
    try:
        request = build_visual_request(
            "unread_top_entries", "entry_check", inputs,
            capture_ref=capture_ref, expected_package=expected_package,
            target=target_facts(target),
        )
    except ValueError:
        return TopEntryReview(result=VisualReviewResult("input_invalid", reason="visual_request_invalid"))
    review_settings = replace(settings, llm_model=model) if model else settings
    result = review_visual(
        review_settings, request, inputs, transport=transport, prompt_dir=prompt_dir,
        observer=observer,
    )
    if result.observation is None:
        return TopEntryReview(result=result)
    try:
        entries = top_entry_states(result.observation, request)
    except ValueError:
        return TopEntryReview(result=result)
    return TopEntryReview(result=result, entries=entries)


__all__ = [
    "CapturedFrame",
    "TopEntryReview",
    "VisualEvidenceStore",
    "capture_frame",
    "foreground_facts",
    "foreground_page",
    "frame_from_evidence",
    "review_stage",
    "review_top_entries",
    "target_facts",
]
