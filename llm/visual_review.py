"""定义受限视觉审核合同、12 个审核点注册表、图像拼制调用和条件边路由输入。

审核模型只观察同一时刻绑定的前台、截图和 XML 事实，返回步骤、页面观察、控件状态、
帧引用和是否匹配，不返回坐标、命令、聊天正文或发送授权。程序把观察与请求中的目标
身份、前台包和本次请求内的帧引用核对，输出可交给条件边的稳定路由；本模块不驱动
手机、不写数据库、不执行任何业务动作。

入口或恢复阶段的页面不明、加载、遮挡由 ``page_loading``/``page_occluded``/``page_unknown``
等受限观察表达。截图前由设备核验前台包，未核验前台或前台不属于目标应用时不调用模型，
因此不会把其他应用的无关画面作为证据上传。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from config.settings import Settings
from .client import JsonCallResult, Transport, request_json
from .preflight import validate_prompt_file
from .visual_image import (
    ControlCrop,
    FrameImage,
    Rect,
    VisualImageError,
    compose_review_image,
)

VISUAL_PROMPT_VERSION = "visual_review_v1"
_PROMPT_DIRECTORY = Path(__file__).resolve().parent / "prompts"

ReviewPoint = Literal[
    "jobs_list_source",
    "jobs_card_detail",
    "jobs_contact_transition",
    "jobs_greeting_send",
    "jobs_return_list",
    "unread_filter",
    "unread_chat_open",
    "unread_capture",
    "unread_resume",
    "unread_wechat",
    "unread_phone",
    "unread_reply",
]
FrameRole = Literal["single", "before", "action", "after"]
FrameId = Annotated[str, Field(pattern=r"^f[123]$")]
ControlKey = Annotated[str, Field(min_length=1, max_length=32, pattern=r"^[a-z][a-z0-9_]*$")]
ForegroundPage = Literal[
    "home", "jobs", "job_detail", "messages", "chat", "dialog", "login", "unknown",
]
VisualDecision = Literal["matched", "mismatched", "undetermined"]
IdentityObservation = Literal[
    "target_confirmed", "identity_mismatch", "identity_ambiguous", "not_applicable",
]
UndeterminedReason = Literal[
    "image_unreadable", "crop_unclear", "identity_ambiguous", "multiple_candidates",
    "no_expected_element", "transition_in_progress", "other",
]
PageObservation = Literal[
    "jobs_list_new_notice", "jobs_list_new_tab", "jobs_list_recommended", "messages_list",
    "page_loading", "page_empty", "page_occluded", "page_unknown",
    "card_complete", "card_truncated", "card_missing",
    "job_detail_match", "job_detail_mismatch", "job_detail_target",
    "chat_target", "chat_existing", "platform_greeting", "limit_prompt",
    "still_chat", "still_detail",
    "header_control", "inline_attachment_card", "blocking_dialog",
    "input_text_correct", "input_text_incorrect", "input_keyboard_covered",
    "outbound_new", "outbound_absent", "send_failed", "send_inflight",
    "jobs_list_target", "viewport_changed",
    "filter_applied", "filter_unapplied", "filter_restored", "list_loading", "list_occluded",
    "bubble_direction_clear", "bubble_direction_ambiguous", "history_boundary",
    "attachment_card_present", "scroll_overlap",
    "resume_check_appeared", "resume_preview", "resume_no_change",
    "wechat_dialog_confirm", "wechat_returned_chat", "wechat_clock_requesting",
    "phone_dialog_confirm", "phone_returned_chat", "phone_clock_requesting",
    "new_inbound",
]
ControlState = Literal[
    "absent", "present", "enabled", "disabled", "green_check", "clock_requesting",
    "unknown_badge", "preview", "text_correct", "text_incorrect", "keyboard_covered",
    "new", "failed", "inflight", "target_row", "other_row", "system_notification",
    "none", "inline_attachment_card", "blocking_dialog",
    "truncated", "applied", "unapplied", "restored", "loading", "occluded", "dialog_confirm",
]
VisualRoute = Literal["proceed", "recapture", "recover", "pause"]

_RECOVER_PAGES: frozenset[str] = frozenset({"blocking_dialog", "page_occluded"})
_RECAPTURE_PAGES: frozenset[str] = frozenset(
    {"page_loading", "list_loading", "still_detail", "page_unknown"}
)


class StrictModel(BaseModel):
    """拒绝未知字段和隐式类型转换的视觉审核合同基类。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


@dataclass(frozen=True)
class ControlSpec:
    """声明某个审核点在某帧上必须核对的控件及其允许状态。"""

    control_key: str
    label: str
    frame_role: FrameRole
    allowed_states: tuple[ControlState, ...]


@dataclass(frozen=True)
class ReviewSpec:
    """声明一个审核点的帧角色、页面观察、控件和匹配成功的观察集合。"""

    review_point: ReviewPoint
    frames: tuple[FrameRole, ...]
    identity_required: bool
    allowed_observations: tuple[PageObservation, ...]
    matched_observations: tuple[PageObservation, ...]
    controls: tuple[ControlSpec, ...] = ()

    def __post_init__(self) -> None:
        """确保匹配集合属于允许观察、控件帧角色存在，避免注册表自相矛盾。"""

        if not set(self.matched_observations) <= set(self.allowed_observations):
            raise ValueError("visual_matched_observation_not_allowed")
        if any(control.frame_role not in self.frames for control in self.controls):
            raise ValueError("visual_control_frame_role_missing")


def _pair(*observations: PageObservation) -> tuple[PageObservation, ...]:
    """把可变参数收敛成只读观察元组。"""

    return observations


_REVIEW_SPECS: dict[ReviewPoint, ReviewSpec] = {
    "jobs_list_source": ReviewSpec(
        review_point="jobs_list_source",
        frames=("single",),
        identity_required=False,
        allowed_observations=_pair(
            "jobs_list_new_notice", "jobs_list_new_tab", "jobs_list_recommended",
            "messages_list", "page_loading", "page_empty", "page_occluded", "page_unknown",
        ),
        matched_observations=_pair("jobs_list_new_notice", "jobs_list_new_tab"),
    ),
    "jobs_card_detail": ReviewSpec(
        review_point="jobs_card_detail",
        frames=("single",),
        identity_required=True,
        allowed_observations=_pair(
            "card_complete", "card_truncated", "card_missing",
            "job_detail_match", "job_detail_mismatch", "page_loading", "page_occluded",
            "page_unknown",
        ),
        matched_observations=_pair("card_complete", "job_detail_match"),
        controls=(
            ControlSpec("card_visibility", "卡片可见性", "single",
                        ("present", "absent", "truncated")),
        ),
    ),
    "jobs_contact_transition": ReviewSpec(
        review_point="jobs_contact_transition",
        frames=("before", "after"),
        identity_required=True,
        allowed_observations=_pair(
            "job_detail_target", "chat_target", "chat_existing", "platform_greeting",
            "limit_prompt", "still_detail", "page_loading", "page_occluded", "page_unknown",
        ),
        matched_observations=_pair("chat_target", "chat_existing", "platform_greeting"),
        controls=(
            ControlSpec("contact_button", "沟通入口", "before", ("enabled", "disabled", "absent")),
        ),
    ),
    "jobs_greeting_send": ReviewSpec(
        review_point="jobs_greeting_send",
        frames=("before", "after"),
        identity_required=True,
        allowed_observations=_pair(
            "input_text_correct", "input_text_incorrect", "input_keyboard_covered",
            "outbound_new", "outbound_absent", "send_failed", "send_inflight",
            "page_loading", "page_unknown",
        ),
        matched_observations=_pair("outbound_new"),
        controls=(
            ControlSpec("greeting_input", "招呼输入框", "before",
                        ("text_correct", "text_incorrect", "keyboard_covered", "absent")),
            ControlSpec("outbound_bubble", "新增出站气泡", "after",
                        ("new", "absent", "failed", "inflight")),
        ),
    ),
    "jobs_return_list": ReviewSpec(
        review_point="jobs_return_list",
        frames=("before", "after"),
        identity_required=False,
        allowed_observations=_pair(
            "jobs_list_target", "still_chat", "page_loading", "page_occluded",
            "viewport_changed", "page_unknown",
        ),
        matched_observations=_pair("jobs_list_target", "viewport_changed"),
    ),
    "unread_filter": ReviewSpec(
        review_point="unread_filter",
        frames=("before", "after"),
        identity_required=False,
        allowed_observations=_pair(
            "filter_applied", "filter_unapplied", "filter_restored",
            "list_loading", "list_occluded", "page_unknown",
        ),
        matched_observations=_pair("filter_applied", "filter_restored"),
        controls=(
            ControlSpec("unread_badge", "未读角标", "after",
                        ("present", "absent", "unknown_badge", "system_notification")),
        ),
    ),
    "unread_chat_open": ReviewSpec(
        review_point="unread_chat_open",
        frames=("single",),
        identity_required=True,
        allowed_observations=_pair(
            "chat_target", "header_control", "inline_attachment_card",
            "blocking_dialog", "page_loading", "page_occluded", "page_unknown",
        ),
        matched_observations=_pair("chat_target", "header_control", "inline_attachment_card"),
        controls=(
            ControlSpec("obstruction", "页面遮挡", "single",
                        ("none", "inline_attachment_card", "blocking_dialog")),
        ),
    ),
    "unread_capture": ReviewSpec(
        review_point="unread_capture",
        frames=("single",),
        identity_required=True,
        allowed_observations=_pair(
            "bubble_direction_clear", "bubble_direction_ambiguous", "history_boundary",
            "attachment_card_present", "scroll_overlap", "page_loading", "page_unknown",
        ),
        matched_observations=_pair("bubble_direction_clear"),
    ),
    "unread_resume": ReviewSpec(
        review_point="unread_resume",
        frames=("before", "after"),
        identity_required=True,
        allowed_observations=_pair(
            "resume_check_appeared", "resume_preview", "resume_no_change",
            "page_loading", "page_unknown",
        ),
        matched_observations=_pair("resume_check_appeared"),
        controls=(
            ControlSpec("resume", "简历入口", "before", ("absent", "present", "unknown_badge")),
            ControlSpec("resume", "简历入口", "after",
                        ("green_check", "clock_requesting", "unknown_badge", "absent",
                         "present", "preview")),
            ControlSpec("wechat", "微信入口", "after",
                        ("absent", "present", "clock_requesting", "unknown_badge")),
            ControlSpec("phone", "电话入口", "after",
                        ("absent", "present", "clock_requesting", "unknown_badge")),
        ),
    ),
    "unread_wechat": ReviewSpec(
        review_point="unread_wechat",
        frames=("before", "action", "after"),
        identity_required=True,
        allowed_observations=_pair(
            "wechat_dialog_confirm", "wechat_returned_chat", "wechat_clock_requesting",
            "page_loading", "page_occluded", "page_unknown",
        ),
        matched_observations=_pair("wechat_clock_requesting"),
        controls=(
            ControlSpec("wechat", "微信入口", "before",
                        ("absent", "present", "clock_requesting", "unknown_badge")),
            ControlSpec("wechat", "微信入口", "action", ("dialog_confirm", "absent")),
            ControlSpec("wechat", "微信入口", "after",
                        ("clock_requesting", "absent", "present", "unknown_badge")),
            ControlSpec("phone", "电话入口", "after",
                        ("absent", "present", "clock_requesting", "unknown_badge")),
            ControlSpec("resume", "简历入口", "after",
                        ("absent", "present", "green_check", "clock_requesting",
                         "unknown_badge")),
        ),
    ),
    "unread_phone": ReviewSpec(
        review_point="unread_phone",
        frames=("before", "action", "after"),
        identity_required=True,
        allowed_observations=_pair(
            "phone_dialog_confirm", "phone_returned_chat", "phone_clock_requesting",
            "page_loading", "page_occluded", "page_unknown",
        ),
        matched_observations=_pair("phone_clock_requesting"),
        controls=(
            ControlSpec("phone", "电话入口", "before",
                        ("absent", "present", "clock_requesting", "unknown_badge")),
            ControlSpec("phone", "电话入口", "action", ("dialog_confirm", "absent")),
            ControlSpec("phone", "电话入口", "after",
                        ("clock_requesting", "absent", "present", "unknown_badge")),
            ControlSpec("wechat", "微信入口", "after",
                        ("absent", "present", "clock_requesting", "unknown_badge")),
            ControlSpec("resume", "简历入口", "after",
                        ("absent", "present", "green_check", "clock_requesting",
                         "unknown_badge")),
        ),
    ),
    "unread_reply": ReviewSpec(
        review_point="unread_reply",
        frames=("before", "after"),
        identity_required=True,
        allowed_observations=_pair(
            "chat_target", "new_inbound", "outbound_new", "outbound_absent",
            "send_failed", "send_inflight", "page_loading", "page_unknown",
        ),
        matched_observations=_pair("outbound_new"),
        controls=(
            ControlSpec("reply_input", "回复输入框", "before",
                        ("text_correct", "text_incorrect", "absent")),
            ControlSpec("outbound_bubble", "新增出站气泡", "after",
                        ("new", "absent", "failed", "inflight")),
        ),
    ),
}

REVIEW_POINTS: tuple[ReviewPoint, ...] = tuple(_REVIEW_SPECS)


def review_spec(review_point: ReviewPoint) -> ReviewSpec:
    """返回某个审核点的只读注册项，供工作流构建请求前查询。"""

    return _REVIEW_SPECS[review_point]


class ForegroundFacts(StrictModel):
    """绑定同一次采集由设备核验的前台页面与应用包。"""

    page: ForegroundPage
    package: Annotated[str, Field(min_length=1, max_length=120)] | None
    capture_verified: bool

    @model_validator(mode="after")
    def verified_capture_names_package(self) -> "ForegroundFacts":
        """前台已核验时必须给出应用包，未核验时不得伪造包名。"""

        if self.capture_verified and self.package is None:
            raise ValueError("foreground_package_missing")
        if self.capture_verified and not self.package.strip():
            raise ValueError("foreground_package_empty")
        return self


class TargetFacts(StrictModel):
    """承载来自 XML 的目标身份事实，不含聊天正文或凭据。"""

    job: Annotated[str, Field(min_length=1, max_length=120, repr=False)] | None = None
    company: Annotated[str, Field(min_length=1, max_length=120, repr=False)] | None = None
    contact: Annotated[str, Field(min_length=1, max_length=80, repr=False)] | None = None
    conversation_ref: Annotated[str, Field(min_length=1, max_length=80)] | None = None
    job_ref: Annotated[str, Field(min_length=1, max_length=80)] | None = None

    @model_validator(mode="after")
    def at_least_one_identity_fact(self) -> "TargetFacts":
        """要求至少一个可核对的 XML 身份事实，避免空身份放行。"""

        if not any((self.job, self.company, self.contact,
                    self.conversation_ref, self.job_ref)):
            raise ValueError("target_facts_empty")
        return self


class VisualFrame(StrictModel):
    """描述本次请求中的一帧、其帧序角色和原始证据引用。"""

    frame_id: FrameId
    role: FrameRole
    caption: Annotated[str, Field(min_length=1, max_length=80)]
    source_ref: Annotated[str, Field(min_length=1, max_length=200)]


class ControlExpectation(StrictModel):
    """声明某一帧上必须核对的控件及其允许状态。"""

    control_key: ControlKey
    label: Annotated[str, Field(min_length=1, max_length=40)]
    frame_id: FrameId
    allowed_states: Annotated[list[ControlState], Field(min_length=1, max_length=8)]

    @model_validator(mode="after")
    def unique_states(self) -> "ControlExpectation":
        """拒绝重复允许状态，避免输出歧义。"""

        if len(self.allowed_states) != len(set(self.allowed_states)):
            raise ValueError("duplicate_control_state")
        return self


class VisualReviewRequest(StrictModel):
    """为视觉审核模型提供同次采集证据、目标事实和受限观察集合。"""

    contract_version: Literal["visual_review.v1"]
    prompt_version: Annotated[str, Field(min_length=1, max_length=80)]
    capture_ref: Annotated[str, Field(min_length=1, max_length=120)]
    review_point: ReviewPoint
    goal: Annotated[str, Field(min_length=1, max_length=200)]
    frames: Annotated[list[VisualFrame], Field(min_length=1, max_length=3)]
    allowed_observations: Annotated[list[PageObservation], Field(min_length=1, max_length=12)]
    control_expectations: Annotated[list[ControlExpectation], Field(max_length=8)]
    identity_required: bool
    target: TargetFacts | None
    foreground: ForegroundFacts

    @model_validator(mode="after")
    def frames_are_ordered_and_consistent(self) -> "VisualReviewRequest":
        """校验帧序号、帧角色顺序、身份和控件引用的一致性。"""

        roles = tuple(frame.role for frame in self.frames)
        if roles not in {("single",), ("before", "after"), ("before", "action", "after")}:
            raise ValueError("frame_role_order_invalid")
        for index, frame in enumerate(self.frames, start=1):
            if frame.frame_id != f"f{index}":
                raise ValueError("frame_order_mismatch")
        if len(set(self.allowed_observations)) != len(self.allowed_observations):
            raise ValueError("duplicate_allowed_observation")
        frame_ids = {frame.frame_id for frame in self.frames}
        pairs = [(control.control_key, control.frame_id) for control in self.control_expectations]
        if any(control.frame_id not in frame_ids for control in self.control_expectations):
            raise ValueError("control_frame_not_supplied")
        if len(pairs) != len(set(pairs)):
            raise ValueError("duplicate_control_expectation")
        if self.identity_required and self.target is None:
            raise ValueError("target_facts_required")
        return self


class ControlObservation(StrictModel):
    """记录模型对某个控件在某一帧上的单项观察。"""

    control_key: ControlKey
    frame_id: FrameId
    state: ControlState


class VisualObservationOutput(StrictModel):
    """限制模型只返回步骤、页面观察、身份、控件状态和帧引用。"""

    step: ReviewPoint
    decision: VisualDecision
    observed_page: PageObservation
    identity: IdentityObservation
    foreground_matches: bool
    control_states: Annotated[list[ControlObservation], Field(max_length=8)]
    evidence_frames: Annotated[list[FrameId], Field(min_length=1, max_length=3)]
    undetermined_reason: UndeterminedReason | None

    @model_validator(mode="after")
    def unique_references(self) -> "VisualObservationOutput":
        """拒绝重复帧引用和重复控件观察，避免伪造或歧义。"""

        if len(self.evidence_frames) != len(set(self.evidence_frames)):
            raise ValueError("duplicate_evidence_frame")
        pairs = [(row.control_key, row.frame_id) for row in self.control_states]
        if len(pairs) != len(set(pairs)):
            raise ValueError("duplicate_control_observation")
        if self.decision == "undetermined" and self.undetermined_reason is None:
            raise ValueError("undetermined_reason_required")
        if self.decision != "undetermined" and self.undetermined_reason is not None:
            raise ValueError("undetermined_reason_unexpected")
        return self


def validate_visual_observation(
    observation: VisualObservationOutput,
    request: VisualReviewRequest,
) -> None:
    """核对步骤、帧顺序、帧引用、控件绑定、身份与观察集合，失败抛 ValueError。"""

    if observation.step != request.review_point:
        raise ValueError("visual_step_mismatch")
    if observation.observed_page not in request.allowed_observations:
        raise ValueError("visual_observation_not_allowed")
    spec = _REVIEW_SPECS[request.review_point]
    if (observation.decision == "matched"
            and observation.observed_page not in spec.matched_observations):
        raise ValueError("visual_matched_observation_inconsistent")

    declared = [frame.frame_id for frame in request.frames]
    if any(frame_id not in declared for frame_id in observation.evidence_frames):
        raise ValueError("visual_frame_not_supplied")
    indices = [declared.index(frame_id) for frame_id in observation.evidence_frames]
    if indices != sorted(indices):
        raise ValueError("visual_frame_order_mismatch")
    if observation.decision != "undetermined" and observation.evidence_frames != declared:
        raise ValueError("visual_frame_order_mismatch")

    expected = {
        (control.control_key, control.frame_id): control
        for control in request.control_expectations
    }
    actual = {
        (row.control_key, row.frame_id): row
        for row in observation.control_states
    }
    if set(actual) != set(expected):
        raise ValueError("visual_control_binding_mismatch")
    for key, row in actual.items():
        if row.state not in expected[key].allowed_states:
            raise ValueError("visual_control_state_not_allowed")

    if request.identity_required:
        if observation.identity == "not_applicable":
            raise ValueError("visual_identity_missing")
    elif observation.identity != "not_applicable":
        raise ValueError("visual_identity_not_applicable")

    if observation.decision == "matched":
        if not observation.foreground_matches:
            raise ValueError("visual_foreground_conflict")
        if request.identity_required and observation.identity != "target_confirmed":
            raise ValueError("visual_identity_not_confirmed")
        if not request.identity_required and observation.identity != "not_applicable":
            raise ValueError("visual_identity_not_applicable")


def route_observation(
    observation: VisualObservationOutput,
    request: VisualReviewRequest,
) -> VisualRoute:
    """把已校验观察映射为条件边输入；不执行动作，只给出分类路由。"""

    if not observation.foreground_matches:
        return "recapture"
    if observation.decision == "matched":
        return "proceed"
    if observation.decision == "undetermined":
        return "recapture"
    if observation.observed_page in _RECOVER_PAGES:
        return "recover"
    if observation.observed_page in _RECAPTURE_PAGES:
        return "recapture"
    return "pause"


@dataclass(frozen=True)
class FrameInput:
    """承载构建请求和拼图所需的单帧 PNG、证据引用和可选区域。"""

    frame_id: FrameId
    role: FrameRole
    caption: str
    source_ref: str
    png: bytes = field(repr=False)
    crop: Rect | None = None
    masks: tuple[Rect, ...] = ()


def _role_frame_id(frames: tuple[FrameRole, ...]) -> dict[FrameRole, FrameId]:
    """把审核点声明的帧角色映射到有序帧序号。"""

    return {role: f"f{index}" for index, role in enumerate(frames, start=1)}


def build_visual_request(
    review_point: ReviewPoint,
    frames: tuple[FrameInput, ...] | list[FrameInput],
    *,
    capture_ref: str,
    foreground: ForegroundFacts,
    target: TargetFacts | None = None,
    goal: str | None = None,
    prompt_version: str = VISUAL_PROMPT_VERSION,
) -> VisualReviewRequest:
    """按审核点注册表构建受限请求，绑定目标身份、前台和帧引用顺序。"""

    spec = _REVIEW_SPECS[review_point]
    if tuple(frame.role for frame in frames) != spec.frames:
        raise ValueError("visual_frames_mismatch")
    role_ids = _role_frame_id(spec.frames)
    visual_frames = [
        VisualFrame(
            frame_id=frame.frame_id,
            role=frame.role,
            caption=frame.caption,
            source_ref=frame.source_ref,
        )
        for frame in frames
    ]
    controls = [
        ControlExpectation(
            control_key=control.control_key,
            label=control.label,
            frame_id=role_ids[control.frame_role],
            allowed_states=list(control.allowed_states),
        )
        for control in spec.controls
    ]
    return VisualReviewRequest(
        contract_version="visual_review.v1",
        prompt_version=prompt_version,
        capture_ref=capture_ref,
        review_point=review_point,
        goal=goal or f"审核步骤 {review_point} 的页面与目标状态",
        frames=visual_frames,
        allowed_observations=list(spec.allowed_observations),
        control_expectations=controls,
        identity_required=spec.identity_required,
        target=target,
        foreground=foreground,
    )


@dataclass(frozen=True)
class VisualReviewResult:
    """返回稳定状态、条件边路由、脱敏观察和本次帧的原始证据引用。"""

    status: str
    route: VisualRoute | None = None
    reason: str | None = None
    observation: VisualObservationOutput | None = field(default=None, repr=False)
    frames: tuple[tuple[str, str], ...] = ()
    image_bytes: int = 0

    @property
    def passed(self) -> bool:
        """指示模型观察已核验且条件边可以放行对应步骤。"""

        return self.status == "passed" and self.route == "proceed"


def _prompt_path(prompt_dir: str | Path | None) -> Path:
    """解析视觉审核提示词路径，默认使用本模块外置提示词目录。"""

    base = Path(prompt_dir) if prompt_dir is not None else _PROMPT_DIRECTORY
    return base / "visual_review" / "system.md"


def review_visual(
    settings: Settings,
    request: VisualReviewRequest,
    frames: tuple[FrameInput, ...] | list[FrameInput],
    *,
    controls: tuple[ControlCrop, ...] | list[ControlCrop] = (),
    transport: Transport | None = None,
    prompt_dir: str | Path | None = None,
    max_width: int = 720,
) -> VisualReviewResult:
    """拼制审核图、调用视觉模型并返回校验后的脱敏观察。

    输入为同一采集的帧 PNG、目标 XML 事实和已核验前台。前台未核验或包名缺失时
    不调用模型、不上传图像。模型输出经过步骤、帧序、引用、控件绑定、身份和前台
    一致性校验；任何非法输出都归为稳定原因码，不返回模型原文。
    """

    frames = tuple(frames)
    frame_refs = tuple((frame.frame_id, frame.source_ref) for frame in frames)
    if not request.foreground.capture_verified or not request.foreground.package:
        return VisualReviewResult(
            "foreground_unverified", reason="visual_foreground_unverified", frames=frame_refs
        )
    if [(frame.frame_id, frame.role) for frame in frames] != [
        (frame.frame_id, frame.role) for frame in request.frames
    ]:
        return VisualReviewResult(
            "input_invalid", reason="visual_frames_mismatch", frames=frame_refs
        )

    prompt = validate_prompt_file(_prompt_path(prompt_dir))
    if not prompt.valid:
        return VisualReviewResult(
            "prompt_invalid", reason=prompt.error_code or "visual_prompt_invalid",
            frames=frame_refs,
        )

    image_inputs = [
        FrameImage(
            frame_id=frame.frame_id,
            role=frame.role,
            png=frame.png,
            crop=frame.crop,
            masks=frame.masks,
        )
        for frame in frames
    ]
    try:
        image = compose_review_image(image_inputs, controls, max_width=max_width)
    except VisualImageError as error:
        return VisualReviewResult("image_invalid", reason=str(error), frames=frame_refs)

    call: JsonCallResult = request_json(
        settings,
        prompt.text or "",
        request,
        response_schema=VisualObservationOutput,
        transport=transport,
        image_png=image,
    )
    if call.error_code:
        return VisualReviewResult(
            "model_failed", reason=call.error_code, frames=frame_refs, image_bytes=len(image)
        )
    try:
        observation = VisualObservationOutput.model_validate(call.value)
        validate_visual_observation(observation, request)
    except (ValueError, TypeError):
        return VisualReviewResult(
            "invalid_output", reason="visual_output_rejected",
            frames=frame_refs, image_bytes=len(image),
        )
    route = route_observation(observation, request)
    status = "passed" if route == "proceed" else route
    reason = None if route == "proceed" else f"visual_route_{route}"
    return VisualReviewResult(
        status=status,
        route=route,
        reason=reason,
        observation=observation,
        frames=frame_refs,
        image_bytes=len(image),
    )


__all__ = [
    "ControlExpectation",
    "ControlObservation",
    "ControlSpec",
    "ForegroundFacts",
    "FrameInput",
    "IdentityObservation",
    "PageObservation",
    "REVIEW_POINTS",
    "ReviewPoint",
    "ReviewSpec",
    "TargetFacts",
    "VISUAL_PROMPT_VERSION",
    "VisualFrame",
    "VisualObservationOutput",
    "VisualReviewRequest",
    "VisualReviewResult",
    "VisualRoute",
    "build_visual_request",
    "review_spec",
    "review_visual",
    "route_observation",
    "validate_visual_observation",
]
