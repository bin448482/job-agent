"""定义受限视觉审核合同、分阶段审核注册表、图像拼制调用和条件边路由输入。

审核模型只观察调用方绑定的同次前台、截图和 XML 事实，返回审核点、阶段、页面观察、
控件状态、帧引用和是否匹配，不返回坐标、命令、聊天正文或发送授权。程序把观察与请求
中的目标身份、前台包、实际帧引用和控件状态逐项核对，输出可交给条件边的稳定路由；
本模块不驱动手机、不写数据库、不执行任何业务动作。

每个审核点按动作阶段拆分：发简历、交换入口、确认、点击和发送前的独立审核只绑定当时
已经存在的真实帧，动作后再用前置帧与后置帧对照。调用方无法用一个阶段声明不存在的
未来帧，也无法把其他应用的截图混入同一审核。

入口或恢复阶段的页面不明、加载、遮挡由 ``page_loading``/``page_occluded``/``page_unknown``
等受限观察表达。适配器逐帧核对设备契约的目标应用包；未核验前台、错包或多帧混入其他
应用时零上传，不把无关画面作为证据发送给模型。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, model_validator

from config.settings import Settings
from .client import JsonCallResult, Transport, request_json
from .preflight import validate_prompt_file
from .schemas import StrictModel
from .visual_image import (
    ControlCrop,
    FrameImage,
    Rect,
    VisualImageError,
    compose_review_image,
)

VISUAL_PROMPT_VERSION = "visual_review_v6"
_PROMPT_DIRECTORY = Path(__file__).resolve().parent / "prompts"

ReviewPoint = Literal[
    "jobs_list_source",
    "jobs_card_detail",
    "jobs_contact_transition",
    "jobs_action_missing",
    "jobs_greeting_send",
    "jobs_return_list",
    "unread_filter",
    "unread_chat_open",
    "unread_capture",
    "unread_resume",
    "unread_wechat",
    "unread_phone",
    "unread_top_entries",
    "unread_reply",
]
FrameRole = Literal["current", "before", "action", "after"]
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
    "job_detail_match", "job_detail_mismatch", "job_detail_target", "job_closed",
    "chat_target", "chat_existing", "platform_greeting", "limit_prompt",
    "still_chat", "still_detail",
    "header_control", "inline_attachment_card", "blocking_dialog",
    "input_text_correct", "input_text_incorrect", "input_keyboard_covered",
    "outbound_new", "outbound_absent", "send_failed", "send_inflight",
    "jobs_list_target", "viewport_changed",
    "filter_applied", "filter_unapplied", "filter_restored", "list_loading", "list_occluded",
    "bubble_direction_clear", "bubble_direction_ambiguous", "history_boundary",
    "attachment_card_present", "scroll_overlap",
    "resume_actionable", "resume_missing", "resume_already_checked",
    "resume_unknown_badge", "resume_no_change",
    "resume_check_appeared", "resume_preview", "resume_requesting",
    "wechat_actionable", "wechat_missing", "wechat_unknown_badge",
    "wechat_already_requesting",
    "wechat_dialog_confirm", "wechat_returned_chat", "wechat_clock_requesting",
    "phone_actionable", "phone_missing", "phone_unknown_badge",
    "phone_already_requesting",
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
VisualRoute = Literal["proceed", "skip", "recapture", "recover", "pause"]
VisualAction = Literal["execute", "skip", "hold"]

_FRAME_SEQUENCES: frozenset[tuple[FrameRole, ...]] = frozenset({
    ("current",),
    ("before",),
    ("action",),
    ("after",),
    ("before", "action"),
    ("action", "after"),
    ("before", "after"),
    ("before", "action", "after"),
})
_RECOVER_PAGES: frozenset[str] = frozenset(
    {"blocking_dialog", "page_occluded", "list_occluded"}
)
_RECAPTURE_PAGES: frozenset[str] = frozenset(
    {
        "page_loading", "list_loading", "still_detail", "page_unknown",
        "resume_unknown_badge", "wechat_unknown_badge", "phone_unknown_badge",
    }
)


@dataclass(frozen=True)
class ControlSpec:
    """声明某个审核阶段在某帧上必须核对的控件及其允许状态。"""

    control_key: str
    label: str
    frame_role: FrameRole
    allowed_states: tuple[ControlState, ...]


@dataclass(frozen=True)
class ControlRule:
    """把某个页面观察绑定到指定帧上的控件允许状态，用于语义一致性校验。"""

    control_key: str
    frame_role: FrameRole
    allowed_states: frozenset[ControlState]


@dataclass(frozen=True)
class StageSpec:
    """声明一个审核阶段所需的真实帧、允许观察、控件和语义规则。"""

    stage: str
    frames: tuple[FrameRole, ...]
    allowed_observations: tuple[PageObservation, ...]
    matched_observations: tuple[PageObservation, ...]
    controls: tuple[ControlSpec, ...] = ()
    rules: tuple[tuple[PageObservation, tuple[ControlRule, ...]], ...] = ()
    skip_observations: tuple[PageObservation, ...] = ()

    def __post_init__(self) -> None:
        """校验帧序列、匹配集合、跳过集合和控件/规则绑定，避免注册表矛盾。"""

        if self.frames not in _FRAME_SEQUENCES:
            raise ValueError("visual_stage_frames_invalid")
        if not set(self.matched_observations) <= set(self.allowed_observations):
            raise ValueError("visual_matched_observation_not_allowed")
        if not set(self.skip_observations) <= set(self.matched_observations):
            raise ValueError("visual_skip_observation_not_matched")
        if any(control.frame_role not in self.frames for control in self.controls):
            raise ValueError("visual_control_frame_role_missing")
        if len({control.control_key + control.frame_role for control in self.controls}) != len(
            self.controls
        ):
            raise ValueError("visual_duplicate_control_spec")
        for observation, rules in self.rules:
            if observation not in self.allowed_observations:
                raise ValueError("visual_rule_observation_not_allowed")
            for rule in rules:
                if rule.frame_role not in self.frames:
                    raise ValueError("visual_rule_frame_role_missing")
                if not any(
                    control.control_key == rule.control_key
                    and control.frame_role == rule.frame_role
                    for control in self.controls
                ):
                    raise ValueError("visual_rule_control_missing")

    def rules_for(self, observation: PageObservation) -> tuple[ControlRule, ...]:
        """返回某个页面观察关联的控件语义规则。"""

        return next(
            (rules for value, rules in self.rules if value == observation), ()
        )


@dataclass(frozen=True)
class ReviewSpec:
    """声明一个审核点的身份要求及其按动作阶段拆分的审核配置。"""

    review_point: ReviewPoint
    identity_required: bool
    stages: tuple[StageSpec, ...]

    def __post_init__(self) -> None:
        """拒绝重复阶段键，避免构建请求时出现歧义。"""

        names = [stage.stage for stage in self.stages]
        if len(names) != len(set(names)):
            raise ValueError("visual_duplicate_stage")

    def stage(self, stage: str) -> StageSpec:
        """按阶段键返回配置，未知阶段抛出稳定错误。"""

        found = next((item for item in self.stages if item.stage == stage), None)
        if found is None:
            raise ValueError("visual_stage_unknown")
        return found


def _pair(*observations: PageObservation) -> tuple[PageObservation, ...]:
    """把可变参数收敛成只读观察元组。"""

    return observations


def _rules(
    *items: tuple[PageObservation, tuple[ControlRule, ...]],
) -> tuple[tuple[PageObservation, tuple[ControlRule, ...]], ...]:
    """把观察规则收敛成只读注册表条目。"""

    return items


def _rule(control_key: str, frame_role: FrameRole,
          *states: ControlState) -> ControlRule:
    """构造一条控件语义规则。"""

    return ControlRule(control_key, frame_role, frozenset(states))


_REVIEW_SPECS: dict[ReviewPoint, ReviewSpec] = {
    "jobs_list_source": ReviewSpec(
        review_point="jobs_list_source",
        identity_required=False,
        stages=(
            StageSpec(
                stage="entry",
                frames=("current",),
                allowed_observations=_pair(
                    "jobs_list_new_notice", "jobs_list_new_tab", "jobs_list_recommended",
                    "messages_list", "page_loading", "page_empty", "page_occluded",
                    "page_unknown",
                ),
                matched_observations=_pair("jobs_list_new_notice", "jobs_list_new_tab"),
            ),
        ),
    ),
    "jobs_card_detail": ReviewSpec(
        review_point="jobs_card_detail",
        identity_required=True,
        stages=(
            StageSpec(
                stage="check",
                frames=("current",),
                allowed_observations=_pair(
                    "card_complete", "card_truncated", "card_missing",
                    "job_detail_match", "job_detail_mismatch", "page_loading",
                    "page_occluded", "page_unknown",
                ),
                matched_observations=_pair("card_complete", "job_detail_match"),
                controls=(
                    ControlSpec("card_visibility", "卡片可见性", "current",
                                ("present", "absent", "truncated")),
                ),
                rules=_rules(
                    ("card_complete", (_rule("card_visibility", "current", "present"),)),
                    ("card_truncated", (_rule("card_visibility", "current", "truncated"),)),
                    ("card_missing", (_rule("card_visibility", "current", "absent"),)),
                ),
            ),
        ),
    ),
    "jobs_contact_transition": ReviewSpec(
        review_point="jobs_contact_transition",
        identity_required=True,
        stages=(
            StageSpec(
                stage="before_contact",
                frames=("current",),
                allowed_observations=_pair(
                    "job_detail_target", "still_detail", "page_loading", "page_occluded",
                    "page_unknown",
                ),
                matched_observations=_pair("job_detail_target"),
                controls=(
                    ControlSpec("contact_button", "沟通入口", "current",
                                ("enabled", "disabled", "absent")),
                ),
                rules=_rules(
                    ("job_detail_target", (_rule("contact_button", "current", "enabled"),)),
                ),
            ),
            StageSpec(
                stage="after_contact",
                frames=("before", "after"),
                allowed_observations=_pair(
                    "chat_target", "chat_existing", "platform_greeting", "limit_prompt",
                    "still_detail", "page_loading", "page_occluded", "page_unknown",
                ),
                matched_observations=_pair(
                    "chat_target", "chat_existing", "platform_greeting"
                ),
                controls=(
                    ControlSpec("contact_button", "沟通入口", "before",
                                ("enabled", "disabled", "absent")),
                ),
            ),
        ),
    ),
    "jobs_action_missing": ReviewSpec(
        review_point="jobs_action_missing",
        identity_required=False,
        stages=(
            StageSpec(
                stage="check",
                frames=("current",),
                allowed_observations=_pair(
                    "job_closed", "still_detail", "page_loading", "page_occluded",
                    "page_unknown",
                ),
                matched_observations=_pair("job_closed"),
                skip_observations=_pair("job_closed"),
                controls=(
                    ControlSpec("contact_button", "沟通入口", "current",
                                ("absent", "enabled", "disabled")),
                ),
                rules=_rules(
                    ("job_closed", (_rule("contact_button", "current", "absent"),)),
                ),
            ),
        ),
    ),
    "jobs_greeting_send": ReviewSpec(
        review_point="jobs_greeting_send",
        identity_required=True,
        stages=(
            StageSpec(
                stage="input_check",
                frames=("current",),
                allowed_observations=_pair(
                    "input_text_correct", "input_text_incorrect", "input_keyboard_covered",
                    "page_loading", "page_unknown",
                ),
                matched_observations=_pair("input_text_correct"),
                controls=(
                    ControlSpec("greeting_input", "招呼输入框", "current",
                                ("text_correct", "text_incorrect", "keyboard_covered",
                                 "absent")),
                ),
                rules=_rules(
                    ("input_text_correct",
                     (_rule("greeting_input", "current", "text_correct"),)),
                    ("input_text_incorrect",
                     (_rule("greeting_input", "current", "text_incorrect"),)),
                    ("input_keyboard_covered",
                     (_rule("greeting_input", "current", "keyboard_covered"),)),
                ),
            ),
            StageSpec(
                stage="send_check",
                frames=("before", "after"),
                allowed_observations=_pair(
                    "outbound_new", "outbound_absent", "send_failed", "send_inflight",
                    "page_loading", "page_unknown",
                ),
                matched_observations=_pair("outbound_new"),
                controls=(
                    ControlSpec("greeting_input", "招呼输入框", "before",
                                ("text_correct", "text_incorrect", "keyboard_covered",
                                 "absent")),
                    ControlSpec("outbound_bubble", "新增出站气泡", "after",
                                ("new", "absent", "failed", "inflight")),
                ),
                rules=_rules(
                    ("outbound_new", (_rule("outbound_bubble", "after", "new"),)),
                    ("outbound_absent", (_rule("outbound_bubble", "after", "absent"),)),
                    ("send_failed", (_rule("outbound_bubble", "after", "failed"),)),
                    ("send_inflight", (_rule("outbound_bubble", "after", "inflight"),)),
                ),
            ),
        ),
    ),
    "jobs_return_list": ReviewSpec(
        review_point="jobs_return_list",
        identity_required=False,
        stages=(
            StageSpec(
                stage="return_check",
                frames=("before", "after"),
                allowed_observations=_pair(
                    "jobs_list_target", "still_chat", "page_loading", "page_occluded",
                    "viewport_changed", "page_unknown",
                ),
                matched_observations=_pair("jobs_list_target", "viewport_changed"),
            ),
        ),
    ),
    "unread_filter": ReviewSpec(
        review_point="unread_filter",
        identity_required=False,
        stages=(
            StageSpec(
                stage="unfiltered_badge_check",
                frames=("current",),
                allowed_observations=_pair("filter_unapplied", "filter_applied", "list_loading",
                                           "list_occluded", "page_unknown"),
                matched_observations=_pair("filter_unapplied"),
                controls=(ControlSpec("unread_badge", "会话行头像旁的未读角标", "current",
                                      ("present", "absent", "unknown_badge", "system_notification")),),
                rules=_rules(("filter_unapplied", (_rule("unread_badge", "current", "present"),))),
            ),
            StageSpec(
                stage="entry",
                frames=("current",),
                allowed_observations=_pair(
                    "filter_applied", "filter_unapplied", "filter_restored",
                    "list_loading", "list_occluded", "page_unknown",
                ),
                matched_observations=_pair("filter_applied", "filter_restored"),
                controls=(
                    ControlSpec("unread_badge", "未读角标", "current",
                                ("present", "absent", "unknown_badge",
                                 "system_notification")),
                ),
            ),
            StageSpec(
                stage="apply_check",
                frames=("before", "after"),
                allowed_observations=_pair(
                    "filter_applied", "filter_unapplied", "filter_restored",
                    "list_loading", "list_occluded", "page_unknown",
                ),
                matched_observations=_pair("filter_applied", "filter_restored"),
                controls=(
                    ControlSpec("unread_badge", "未读角标", "after",
                                ("present", "absent", "unknown_badge",
                                 "system_notification")),
                ),
            ),
        ),
    ),
    "unread_chat_open": ReviewSpec(
        review_point="unread_chat_open",
        identity_required=False,
        stages=(
            StageSpec(
                stage="open_check",
                frames=("current",),
                allowed_observations=_pair(
                    "chat_target", "header_control", "inline_attachment_card",
                    "blocking_dialog", "page_loading", "page_occluded", "page_unknown",
                ),
                matched_observations=_pair(
                    "chat_target", "header_control", "inline_attachment_card"
                ),
                controls=(
                    ControlSpec("obstruction", "页面遮挡", "current",
                                ("none", "inline_attachment_card", "blocking_dialog")),
                ),
                rules=_rules(
                    ("chat_target", (_rule("obstruction", "current", "none"),)),
                    ("header_control", (_rule("obstruction", "current", "none"),)),
                    ("inline_attachment_card",
                     (_rule("obstruction", "current", "inline_attachment_card"),)),
                    ("blocking_dialog",
                     (_rule("obstruction", "current", "blocking_dialog"),)),
                ),
            ),
        ),
    ),
    "unread_capture": ReviewSpec(
        review_point="unread_capture",
        identity_required=False,
        stages=(
            StageSpec(
                stage="capture_check",
                frames=("current",),
                allowed_observations=_pair(
                    "bubble_direction_clear", "bubble_direction_ambiguous",
                    "history_boundary", "attachment_card_present", "scroll_overlap",
                    "page_loading", "page_unknown",
                ),
                matched_observations=_pair("bubble_direction_clear"),
            ),
        ),
    ),
    "unread_resume": ReviewSpec(
        review_point="unread_resume",
        identity_required=True,
        stages=(
            StageSpec(
                stage="existing_check",
                frames=("current",),
                allowed_observations=_pair(
                    "resume_actionable", "resume_missing", "resume_already_checked",
                    "resume_requesting", "resume_unknown_badge", "page_loading", "page_unknown",
                ),
                matched_observations=_pair(
                    "resume_actionable", "resume_already_checked", "resume_requesting"
                ),
                skip_observations=_pair("resume_already_checked", "resume_requesting"),
                controls=(
                    ControlSpec("resume", "简历入口", "current",
                                ("present", "green_check", "clock_requesting", "absent", "unknown_badge")),
                ),
                rules=_rules(
                    ("resume_actionable",
                     (_rule("resume", "current", "present"),)),
                    ("resume_missing",
                     (_rule("resume", "current", "absent"),)),
                    ("resume_already_checked",
                     (_rule("resume", "current", "green_check"),)),
                    ("resume_requesting", (_rule("resume", "current", "clock_requesting"),)),
                    ("resume_unknown_badge",
                     (_rule("resume", "current", "unknown_badge"),)),
                ),
            ),
            StageSpec(
                stage="confirm_check",
                frames=("before", "after"),
                allowed_observations=_pair("resume_preview", "page_loading", "page_unknown"),
                matched_observations=_pair("resume_preview"),
                controls=(ControlSpec("resume", "附件简历弹窗确认按钮", "after",
                                      ("dialog_confirm", "absent")),),
                rules=_rules(("resume_preview", (_rule("resume", "after", "dialog_confirm"),))),
            ),
            StageSpec(
                stage="after_click",
                frames=("before", "after"),
                allowed_observations=_pair(
                    "resume_check_appeared", "resume_requesting", "resume_preview", "resume_no_change",
                    "page_loading", "page_unknown",
                ),
                matched_observations=_pair("resume_check_appeared", "resume_requesting"),
                controls=(
                    ControlSpec("resume", "简历入口", "before",
                                ("absent", "present", "unknown_badge")),
                    ControlSpec("resume", "简历入口", "after",
                                ("green_check", "clock_requesting", "unknown_badge",
                                 "absent", "present", "preview")),
                    ControlSpec("wechat", "微信入口", "after",
                                ("absent", "present", "clock_requesting", "unknown_badge")),
                    ControlSpec("phone", "电话入口", "after",
                                ("absent", "present", "clock_requesting", "unknown_badge")),
                ),
                rules=_rules(
                    ("resume_check_appeared",
                     (_rule("resume", "after", "green_check"),)),
                    ("resume_requesting", (_rule("resume", "after", "clock_requesting"),)),
                    ("resume_preview", (_rule("resume", "after", "preview"),)),
                    ("resume_no_change",
                     (_rule("resume", "after", "absent", "present", "unknown_badge"),)),
                ),
            ),
        ),
    ),
    "unread_wechat": ReviewSpec(
        review_point="unread_wechat",
        identity_required=True,
        stages=(
            StageSpec(
                stage="entry_check",
                frames=("current",),
                allowed_observations=_pair(
                    "wechat_actionable", "wechat_missing", "wechat_unknown_badge",
                    "wechat_already_requesting",
                    "page_loading", "page_occluded", "page_unknown",
                ),
                matched_observations=_pair(
                    "wechat_actionable", "wechat_already_requesting"
                ),
                skip_observations=_pair("wechat_already_requesting"),
                controls=(
                    ControlSpec("wechat", "微信入口", "current",
                                ("present", "clock_requesting", "absent", "unknown_badge")),
                    ControlSpec("resume", "简历入口", "current",
                                ("present", "green_check", "absent", "unknown_badge")),
                    ControlSpec("phone", "电话入口", "current",
                                ("present", "clock_requesting", "absent", "unknown_badge")),
                ),
                rules=_rules(
                    ("wechat_actionable",
                     (_rule("wechat", "current", "present"),)),
                    ("wechat_missing",
                     (_rule("wechat", "current", "absent"),)),
                    ("wechat_unknown_badge",
                     (_rule("wechat", "current", "unknown_badge"),)),
                    ("wechat_already_requesting",
                     (_rule("wechat", "current", "clock_requesting"),)),
                ),
            ),
            StageSpec(
                stage="confirm_check",
                frames=("action",),
                allowed_observations=_pair(
                    "wechat_dialog_confirm", "page_loading", "page_occluded",
                    "page_unknown",
                ),
                matched_observations=_pair("wechat_dialog_confirm"),
                controls=(
                    ControlSpec("wechat", "微信入口", "action",
                                ("dialog_confirm", "absent")),
                ),
                rules=_rules(
                    ("wechat_dialog_confirm",
                     (_rule("wechat", "action", "dialog_confirm"),)),
                ),
            ),
            StageSpec(
                stage="after_return",
                frames=("after",),
                allowed_observations=_pair(
                    "wechat_returned_chat", "wechat_clock_requesting",
                    "page_loading", "page_occluded", "page_unknown",
                ),
                matched_observations=_pair("wechat_clock_requesting"),
                controls=(
                    ControlSpec("wechat", "微信入口", "after",
                                ("clock_requesting", "absent", "present", "unknown_badge")),
                    ControlSpec("resume", "简历入口", "after",
                                ("absent", "present", "green_check", "clock_requesting",
                                 "unknown_badge")),
                    ControlSpec("phone", "电话入口", "after",
                                ("absent", "present", "clock_requesting", "unknown_badge")),
                ),
                rules=_rules(
                    ("wechat_clock_requesting",
                     (_rule("wechat", "after", "clock_requesting"),)),
                    ("wechat_returned_chat",
                     (_rule("wechat", "after", "clock_requesting", "absent", "present",
                            "unknown_badge"),)),
                ),
            ),
        ),
    ),
    "unread_phone": ReviewSpec(
        review_point="unread_phone",
        identity_required=True,
        stages=(
            StageSpec(
                stage="entry_check",
                frames=("current",),
                allowed_observations=_pair(
                    "phone_actionable", "phone_missing", "phone_unknown_badge",
                    "phone_already_requesting",
                    "page_loading", "page_occluded", "page_unknown",
                ),
                matched_observations=_pair(
                    "phone_actionable", "phone_already_requesting"
                ),
                skip_observations=_pair("phone_already_requesting"),
                controls=(
                    ControlSpec("phone", "电话入口", "current",
                                ("present", "clock_requesting", "absent", "unknown_badge")),
                    ControlSpec("resume", "简历入口", "current",
                                ("present", "green_check", "absent", "unknown_badge")),
                    ControlSpec("wechat", "微信入口", "current",
                                ("present", "clock_requesting", "absent", "unknown_badge")),
                ),
                rules=_rules(
                    ("phone_actionable",
                     (_rule("phone", "current", "present"),)),
                    ("phone_missing",
                     (_rule("phone", "current", "absent"),)),
                    ("phone_unknown_badge",
                     (_rule("phone", "current", "unknown_badge"),)),
                    ("phone_already_requesting",
                     (_rule("phone", "current", "clock_requesting"),)),
                ),
            ),
            StageSpec(
                stage="confirm_check",
                frames=("action",),
                allowed_observations=_pair(
                    "phone_dialog_confirm", "page_loading", "page_occluded",
                    "page_unknown",
                ),
                matched_observations=_pair("phone_dialog_confirm"),
                controls=(
                    ControlSpec("phone", "电话入口", "action",
                                ("dialog_confirm", "absent")),
                ),
                rules=_rules(
                    ("phone_dialog_confirm",
                     (_rule("phone", "action", "dialog_confirm"),)),
                ),
            ),
            StageSpec(
                stage="after_return",
                frames=("after",),
                allowed_observations=_pair(
                    "phone_returned_chat", "phone_clock_requesting",
                    "page_loading", "page_occluded", "page_unknown",
                ),
                matched_observations=_pair("phone_clock_requesting"),
                controls=(
                    ControlSpec("phone", "电话入口", "after",
                                ("clock_requesting", "absent", "present", "unknown_badge")),
                    ControlSpec("resume", "简历入口", "after",
                                ("absent", "present", "green_check", "clock_requesting",
                                 "unknown_badge")),
                    ControlSpec("wechat", "微信入口", "after",
                                ("absent", "present", "clock_requesting", "unknown_badge")),
                ),
                rules=_rules(
                    ("phone_clock_requesting",
                     (_rule("phone", "after", "clock_requesting"),)),
                    ("phone_returned_chat",
                     (_rule("phone", "after", "clock_requesting", "absent", "present",
                            "unknown_badge"),)),
                ),
            ),
        ),
    ),
    "unread_top_entries": ReviewSpec(
        review_point="unread_top_entries",
        identity_required=True,
        stages=(
            StageSpec(
                stage="entry_check",
                frames=("current",),
                allowed_observations=_pair(
                    "chat_target", "page_loading", "page_occluded", "page_unknown",
                ),
                matched_observations=_pair("chat_target"),
                controls=(
                    ControlSpec("resume", "简历入口", "current",
                                ("present", "green_check", "clock_requesting", "absent",
                                 "unknown_badge")),
                    ControlSpec("wechat", "微信入口", "current",
                                ("present", "clock_requesting", "absent", "unknown_badge")),
                    ControlSpec("phone", "电话入口", "current",
                                ("present", "clock_requesting", "absent", "unknown_badge")),
                ),
            ),
        ),
    ),
    "unread_reply": ReviewSpec(
        review_point="unread_reply",
        identity_required=False,
        stages=(
            StageSpec(
                stage="input_check",
                frames=("current",),
                allowed_observations=_pair(
                    "input_text_correct", "input_text_incorrect", "page_loading",
                    "page_unknown",
                ),
                matched_observations=_pair("input_text_correct"),
                controls=(
                    ControlSpec("reply_input", "回复输入框", "current",
                                ("text_correct", "text_incorrect", "absent")),
                ),
                rules=_rules(
                    ("input_text_correct",
                     (_rule("reply_input", "current", "text_correct"),)),
                    ("input_text_incorrect",
                     (_rule("reply_input", "current", "text_incorrect"),)),
                ),
            ),
            StageSpec(
                stage="send_check",
                frames=("before", "after"),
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
                rules=_rules(
                    ("outbound_new", (_rule("outbound_bubble", "after", "new"),)),
                    ("outbound_absent", (_rule("outbound_bubble", "after", "absent"),)),
                    ("send_failed", (_rule("outbound_bubble", "after", "failed"),)),
                    ("send_inflight", (_rule("outbound_bubble", "after", "inflight"),)),
                ),
            ),
        ),
    ),
}

REVIEW_POINTS: tuple[ReviewPoint, ...] = tuple(_REVIEW_SPECS)


def review_spec(review_point: ReviewPoint) -> ReviewSpec:
    """返回某个审核点的只读注册项，供工作流构建请求前查询阶段。"""

    return _REVIEW_SPECS[review_point]


class ForegroundFacts(StrictModel):
    """绑定某一帧采集时由设备核验的前台页面与应用包。"""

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

    job: Annotated[str | None, Field(min_length=1, max_length=120, repr=False)] = None
    company: Annotated[str | None, Field(min_length=1, max_length=120, repr=False)] = None
    contact: Annotated[str | None, Field(min_length=1, max_length=80, repr=False)] = None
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
    """描述本阶段的一帧、其帧序角色、原始证据引用和同次前台事实。"""

    frame_id: FrameId
    role: FrameRole
    caption: Annotated[str, Field(min_length=1, max_length=80)]
    source_ref: Annotated[str, Field(min_length=1, max_length=200)]
    foreground: ForegroundFacts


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
    """为视觉审核模型提供某一阶段的真实帧、目标事实和受限观察集合。"""

    contract_version: Literal["visual_review.v1"]
    prompt_version: Annotated[str, Field(min_length=1, max_length=80)]
    capture_ref: Annotated[str, Field(min_length=1, max_length=120)]
    review_point: ReviewPoint
    stage: Annotated[str, Field(min_length=1, max_length=40, pattern=r"^[a-z][a-z0-9_]*$")]
    goal: Annotated[str, Field(min_length=1, max_length=200)]
    expected_package: Annotated[str, Field(min_length=1, max_length=120)]
    frames: Annotated[list[VisualFrame], Field(min_length=1, max_length=3)]
    allowed_observations: Annotated[list[PageObservation], Field(min_length=1, max_length=14)]
    control_expectations: Annotated[list[ControlExpectation], Field(max_length=8)]
    identity_required: bool
    target: TargetFacts | None

    @model_validator(mode="after")
    def frames_are_ordered_and_consistent(self) -> "VisualReviewRequest":
        """校验帧序号、帧角色顺序、身份和控件引用的一致性。"""

        roles = tuple(frame.role for frame in self.frames)
        if roles not in _FRAME_SEQUENCES:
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
    """限制模型只返回审核点、阶段、页面观察、身份、控件状态和帧引用。"""

    step: ReviewPoint
    stage: Annotated[str, Field(min_length=1, max_length=40, pattern=r"^[a-z][a-z0-9_]*$")]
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
    """核对步骤/阶段、帧顺序、帧引用、控件绑定/语义、身份与观察集合。"""

    if observation.step != request.review_point:
        raise ValueError("visual_step_mismatch")
    if observation.stage != request.stage:
        raise ValueError("visual_stage_mismatch")
    if observation.observed_page not in request.allowed_observations:
        raise ValueError("visual_observation_not_allowed")
    spec = _REVIEW_SPECS[request.review_point]
    stage = spec.stage(request.stage)
    if (observation.decision == "matched"
            and observation.observed_page not in stage.matched_observations):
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

    frame_by_role = {frame.role: frame.frame_id for frame in request.frames}
    for rule in stage.rules_for(observation.observed_page):
        frame_id = frame_by_role.get(rule.frame_role)
        if frame_id is None or (rule.control_key, frame_id) not in actual:
            raise ValueError("visual_control_binding_mismatch")
        if actual[(rule.control_key, frame_id)].state not in rule.allowed_states:
            raise ValueError("visual_control_observation_conflict")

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
    elif (observation.decision == "mismatched"
          and observation.identity == "target_confirmed"
          and observation.observed_page in stage.matched_observations):
        raise ValueError("visual_decision_identity_conflict")


def visual_action(route: VisualRoute | None) -> VisualAction:
    """把路由映射为业务图可消费的动作：执行、跳过点击或保持现场。"""

    if route == "proceed":
        return "execute"
    if route == "skip":
        return "skip"
    return "hold"


def route_observation(
    observation: VisualObservationOutput,
    request: VisualReviewRequest,
) -> VisualRoute:
    """把已校验观察映射为条件边输入；不执行动作，只给出可辨别路由。

    ``proceed`` 只表示入口可辨且可执行，``skip`` 表示已完成或请求中应跳过点击；
    缺失、无法判读、加载、遮挡和错会话都不会返回执行。
    """

    stage = review_spec(request.review_point).stage(request.stage)
    if not observation.foreground_matches:
        return "recapture"
    if observation.decision == "matched":
        if observation.observed_page in stage.skip_observations:
            return "skip"
        return "proceed"
    if observation.decision == "undetermined":
        return "recapture"
    if observation.observed_page in _RECOVER_PAGES:
        return "recover"
    if observation.observed_page in _RECAPTURE_PAGES:
        return "recapture"
    return "pause"


TOP_ENTRY_KEYS: tuple[str, ...] = ("resume", "wechat", "phone")
TopEntryStatus = Literal[
    "actionable", "already_checked", "requesting", "missing", "unknown",
]
_TOP_ENTRY_STATUS: dict[str, tuple[TopEntryStatus, VisualRoute]] = {
    "present": ("actionable", "proceed"),
    "green_check": ("already_checked", "skip"),
    "clock_requesting": ("requesting", "skip"),
    "absent": ("missing", "pause"),
    "unknown_badge": ("unknown", "recapture"),
}


@dataclass(frozen=True)
class TopEntryState:
    """表示一次联合审核对单个顶部入口的可辨别状态与建议动作。"""

    control_key: str
    status: TopEntryStatus
    route: VisualRoute
    action: VisualAction
    control_state: ControlState


def top_entry_states(
    observation: VisualObservationOutput,
    request: VisualReviewRequest,
) -> tuple[TopEntryState, ...]:
    """把联合审核观察拆成简历/微信/电话三个独立状态，供图节点分别路由。

    只接受已通过 ``validate_visual_observation`` 的 ``unread_top_entries`` 观察。只有
    结论为 ``chat_target`` 且匹配时才逐项读取控件状态：可操作给执行、勾选和请求中给
    跳过、缺失暂停、无法判读重取证。页面加载、遮挡、不明或身份不符时三项统一为
    未知并保持现场，不因一个入口未知而伪造其它入口状态。
    """

    if request.review_point != "unread_top_entries":
        raise ValueError("visual_top_entry_review_required")
    stage = review_spec("unread_top_entries").stage(request.stage)
    if (observation.observed_page not in stage.matched_observations
            or observation.decision != "matched"):
        route = route_observation(observation, request)
        action = visual_action(route)
        return tuple(
            TopEntryState(key, "unknown", route, action, "unknown_badge")  # type: ignore[arg-type]
            for key in TOP_ENTRY_KEYS
        )
    states = {row.control_key: row.state for row in observation.control_states}
    entries: list[TopEntryState] = []
    for key in TOP_ENTRY_KEYS:
        state = states[key]
        status, route = _TOP_ENTRY_STATUS[state]
        entries.append(TopEntryState(key, status, route, visual_action(route), state))
    return tuple(entries)


@dataclass(frozen=True)
class FrameInput:
    """承载构建请求和拼图所需的单帧 PNG、证据引用、前台事实和可选区域。"""

    frame_id: FrameId
    role: FrameRole
    caption: str
    source_ref: str
    png: bytes = field(repr=False)
    foreground: ForegroundFacts = field(repr=False)
    crop: Rect | None = None
    masks: tuple[Rect, ...] = ()


def _role_frame_id(frames: tuple[FrameRole, ...]) -> dict[FrameRole, FrameId]:
    """把阶段声明的帧角色映射到有序帧序号。"""

    return {role: f"f{index}" for index, role in enumerate(frames, start=1)}


def build_visual_request(
    review_point: ReviewPoint,
    stage: str,
    frames: tuple[FrameInput, ...] | list[FrameInput],
    *,
    capture_ref: str,
    expected_package: str,
    target: TargetFacts | None = None,
    goal: str | None = None,
    prompt_version: str = VISUAL_PROMPT_VERSION,
) -> VisualReviewRequest:
    """按审核点阶段构建受限请求，绑定目标身份、每帧前台和帧引用顺序。

    阶段声明决定必需帧角色；调用方只能提供该阶段当下已经存在的真实帧，无法声明
    尚不存在的未来帧。``expected_package`` 由调用方从设备契约传入目标应用包。
    """

    spec = _REVIEW_SPECS[review_point]
    stage_spec = spec.stage(stage)
    if tuple(frame.role for frame in frames) != stage_spec.frames:
        raise ValueError("visual_frames_mismatch")
    role_ids = _role_frame_id(stage_spec.frames)
    visual_frames = [
        VisualFrame(
            frame_id=frame.frame_id,
            role=frame.role,
            caption=frame.caption,
            source_ref=frame.source_ref,
            foreground=frame.foreground,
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
        for control in stage_spec.controls
    ]
    return VisualReviewRequest(
        contract_version="visual_review.v1",
        prompt_version=prompt_version,
        capture_ref=capture_ref,
        review_point=review_point,
        stage=stage,
        goal=goal or f"审核 {review_point}/{stage} 阶段的页面与目标状态",
        expected_package=expected_package,
        frames=visual_frames,
        allowed_observations=list(stage_spec.allowed_observations),
        control_expectations=controls,
        identity_required=spec.identity_required,
        target=target,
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

    @property
    def action(self) -> VisualAction:
        """返回业务图可消费的下一动作：执行、跳过点击或保持现场。"""

        return visual_action(self.route)

    @property
    def clickable(self) -> bool:
        """指示该结果是否允许执行一次点击；只有 execute 为真。"""

        return self.action == "execute"


def _prompt_path(prompt_dir: str | Path | None) -> Path:
    """解析视觉审核提示词路径，默认使用本模块外置提示词目录。"""

    base = Path(prompt_dir) if prompt_dir is not None else _PROMPT_DIRECTORY
    return base / "visual_review" / "system.md"


def _frames_declared(actual: tuple[FrameInput, ...],
                     request: VisualReviewRequest) -> bool:
    """核对实际帧与请求声明在序号、角色、说明和原始引用上完全一致。"""

    if len(actual) != len(request.frames):
        return False
    for frame, declared in zip(actual, request.frames):
        if (frame.frame_id, frame.role, frame.caption, frame.source_ref) != (
            declared.frame_id, declared.role, declared.caption, declared.source_ref
        ):
            return False
        if frame.foreground != declared.foreground:
            return False
    return True


def _foreground_allowed(actual: tuple[FrameInput, ...], expected_package: str) -> bool:
    """逐帧要求设备已核验前台且应用包等于设备契约的目标包。"""

    return all(
        frame.foreground.capture_verified
        and frame.foreground.package is not None
        and frame.foreground.package == expected_package
        for frame in actual
    )


def review_visual(
    settings: Settings,
    request: VisualReviewRequest,
    frames: tuple[FrameInput, ...] | list[FrameInput],
    *,
    controls: tuple[ControlCrop, ...] | list[ControlCrop] = (),
    transport: Transport | None = None,
    prompt_dir: str | Path | None = None,
    max_width: int = 720,
    observer: Any = None,
) -> VisualReviewResult:
    """拼制审核图、调用视觉模型并返回校验后的脱敏观察。

    传输前先逐帧核对实际输入与请求声明的帧序号、角色、说明、原始证据引用和前台事实，
    再要求每帧前台已核验且包名等于 ``request.expected_package``。任一不一致返回稳定
    原因码并零上传。模型输出经过步骤/阶段、帧序、引用、控件绑定/语义、身份和前台
    一致性校验；任何非法输出都归为稳定原因码，不返回模型原文。
    """

    frames = tuple(frames)
    frame_refs = tuple((frame.frame_id, frame.source_ref) for frame in frames)
    if not _frames_declared(frames, request):
        return VisualReviewResult(
            "input_invalid", reason="visual_frame_declaration_mismatch", frames=frame_refs
        )
    if not _foreground_allowed(frames, request.expected_package):
        return VisualReviewResult(
            "foreground_unverified", reason="visual_foreground_unverified", frames=frame_refs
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

    stage_spec = _REVIEW_SPECS[request.review_point].stage(request.stage)
    rules = [
        f"{page}: {rule.frame_role}.{rule.control_key} = {' / '.join(sorted(rule.allowed_states))}"
        for page, requirements in stage_spec.rules for rule in requirements
    ]
    instructions = (prompt.text or "") + "\n本阶段允许匹配的观察：" + "、".join(stage_spec.matched_observations)
    if rules:
        instructions += "\n同帧观察与控件状态应符合以下对应关系。请根据截图选择观察：\n" + "\n".join(rules)
    call: JsonCallResult = request_json(
        settings,
        instructions,
        request,
        response_schema=VisualObservationOutput,
        include_task_in_input=True,
        transport=transport,
        image_png=image,
        observer=observer,
        stage=f"visual:{request.review_point}/{request.stage}",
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
    "ControlRule",
    "ControlSpec",
    "ForegroundFacts",
    "FrameInput",
    "IdentityObservation",
    "PageObservation",
    "REVIEW_POINTS",
    "ReviewPoint",
    "ReviewSpec",
    "StageSpec",
    "TOP_ENTRY_KEYS",
    "TargetFacts",
    "TopEntryState",
    "TopEntryStatus",
    "VISUAL_PROMPT_VERSION",
    "VisualFrame",
    "VisualObservationOutput",
    "VisualReviewRequest",
    "VisualReviewResult",
    "VisualRoute",
    "VisualAction",
    "build_visual_request",
    "review_spec",
    "review_visual",
    "route_observation",
    "top_entry_states",
    "validate_visual_observation",
    "visual_action",
]
