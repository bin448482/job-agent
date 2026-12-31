"""用 Pydantic v2 定义 HR 决策、LLM 请求、画像、等待话术及 UI 恢复合同。"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator

Intent = Literal["rejected", "declined", "interested", "needs_human", "uncertain"]
ResponseMode = Literal["draft", "none", "human_review", "intent_and_todo_only"]
SubIntent = Literal[
    "attachment", "contact_exchange", "interview", "salary", "job_details",
    "availability", "other",
]
HumanReasonCode = Literal[
    "profile_unconfigured", "interview_requires_human", "salary_requires_human",
    "availability_requires_human",
    "attachment_action_requires_todo", "contact_exchange_requires_todo",
    "same_text_message_identity_ambiguous",
    "suspicious_information_request", "media_only_requires_review",
    "context_incomplete", "facts_missing", "other_review_required",
    "salary_insisted", "salary_number_disclosure", "below_salary_floor",
    "role_mismatch", "commitment_requires_human",
]
FactHandling = Literal["answerable", "internal_only", "needs_human"]
FactKind = Literal["fact", "transfer"]
ResumeSection = Literal["summary", "education", "experience", "project", "skill", "award", "other"]
DisclosureStatus = Literal["disclosed", "not_disclosed", "unknown"]
Direction = Literal["inbound", "outbound", "system", "unknown"]
MessageKind = Literal["text", "card", "image", "voice", "unknown"]

FactId = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_]*$")]
ShortText = Annotated[str, Field(min_length=1, max_length=2_000)]
KeyList = Annotated[list[FactId], Field(max_length=40)]

UiAnomalyKind = Literal[
    "blocking_dialog", "unexpected_page", "missing_target", "unknown_anomaly",
    "anti_fraud_info_dialog", "page_restored",
]
UiRecoveryIntent = Literal["dismiss_dialog", "navigate_back", "retry_control", "stop"]
UiPageKind = Literal["chat", "messages", "jobs", "job_detail", "unknown"]
UiControlRole = Literal[
    "dialog_dismiss", "dialog", "back", "retry", "list_item", "button",
    "text_input", "other",
]
UiCandidateId = Annotated[str, Field(min_length=1, max_length=32, pattern=r"^[a-z][a-z0-9_]*$")]
DeviceRecoveryAction = Literal["wait_reread", "retry_same", "scroll_refresh", "dismiss_dialog", "stop"]


class StrictModel(BaseModel):
    """拒绝未知字段和隐式类型转换的基础协议模型。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class ProfileSource(StrictModel):
    """标记画像事实清单来源与单调版本。"""

    kind: Literal["fact_list_markdown"]
    revision: Annotated[int, Field(ge=0)]


PreferenceTerm = Annotated[str, Field(min_length=1, max_length=80)]
PreferenceText = Annotated[str, Field(min_length=1, max_length=300)]


class RolePreferences(StrictModel):
    """本机可选岗位方向偏好；公开仓库不内置任何具体行业或岗位清单。"""

    priority: Annotated[list[PreferenceTerm], Field(default_factory=list, max_length=100, repr=False)]
    avoid: Annotated[list[PreferenceTerm], Field(default_factory=list, max_length=100, repr=False)]
    notes: Annotated[list[PreferenceText], Field(default_factory=list, max_length=20, repr=False)]

    @model_validator(mode="after")
    def terms_and_notes_are_nonblank_and_unique(self) -> "RolePreferences":
        """拒绝空白词项、重复词项和空白说明文本。"""

        for field_name in ("priority", "avoid"):
            values = getattr(self, field_name)
            if any(not value.strip() for value in values):
                raise ValueError("preference_term_empty")
            normalized = [value.strip().casefold() for value in values]
            if len(normalized) != len(set(normalized)):
                raise ValueError("preference_term_duplicate")
        if any(not value.strip() for value in self.notes):
            raise ValueError("preference_note_empty")
        return self


class HrPreferences(StrictModel):
    """可选本机回复偏好；缺失时使用中性安全默认，不假设任何个人偏好。"""

    schema_version: Annotated[Literal[1], Field(repr=False)]
    role_preferences: Annotated[RolePreferences | None, Field(repr=False)] = None
    reply_guidance: Annotated[list[PreferenceText], Field(default_factory=list, max_length=20, repr=False)]
    sensitive_topics: Annotated[list[PreferenceTerm], Field(default_factory=list, max_length=100, repr=False)]
    disclosure_note: Annotated[str | None, Field(max_length=300, repr=False)] = None

    @model_validator(mode="after")
    def guidance_topics_and_note_are_valid(self) -> "HrPreferences":
        """拒绝空白回复偏好、敏感主题或披露说明文本。"""

        if any(not value.strip() for value in self.reply_guidance):
            raise ValueError("preference_guidance_empty")
        if any(not value.strip() for value in self.sensitive_topics):
            raise ValueError("preference_topic_empty")
        normalized = [value.strip().casefold() for value in self.sensitive_topics]
        if len(normalized) != len(set(normalized)):
            raise ValueError("preference_topic_duplicate")
        if self.disclosure_note is not None and not self.disclosure_note.strip():
            raise ValueError("preference_disclosure_note_empty")
        return self


class DecisionPreferences(StrictModel):
    """注入 HR 决策模型的最小可选偏好上下文。"""

    role_priority: Annotated[list[PreferenceTerm], Field(default_factory=list, max_length=100, repr=False)]
    role_avoid: Annotated[list[PreferenceTerm], Field(default_factory=list, max_length=100, repr=False)]
    role_notes: Annotated[list[PreferenceText], Field(default_factory=list, max_length=20, repr=False)]
    reply_guidance: Annotated[list[PreferenceText], Field(default_factory=list, max_length=20, repr=False)]
    sensitive_topics: Annotated[list[PreferenceTerm], Field(default_factory=list, max_length=100, repr=False)]
    disclosure_note: Annotated[str | None, Field(max_length=300, repr=False)] = None


class ProfileIdentity(StrictModel):
    """声明首次回复中的代聊身份披露文本及固定排列顺序。"""

    disclosure: Annotated[str, Field(min_length=1, max_length=100, repr=False)]
    first_reply_order: Literal["answer_then_disclose"]

    @model_validator(mode="after")
    def disclosure_has_no_contact_details(self) -> "ProfileIdentity":
        """Reject phone numbers and email addresses in identity disclosure text."""

        email = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.IGNORECASE)
        phone = re.compile(r"(?<!\d)(?:1[3-9]\d{9}|\+?1[ .()-]?\d{3}[ .()-]?\d{3}[ .-]?\d{4})(?!\d)")
        contact_label = re.compile(
            r"联系方式|手机号|手机号码|电话|微信|邮箱|QQ|contact details|phone number|wechat|email",
            re.IGNORECASE,
        )
        if not self.disclosure.strip():
            raise ValueError("profile_disclosure_empty")
        if (email.search(self.disclosure) or phone.search(self.disclosure)
                or contact_label.search(self.disclosure)):
            raise ValueError("profile_contact_data_forbidden")
        return self


class ProfileFact(StrictModel):
    """保存一条有稳定键、处理权限和来源 revision 的候选人事实。"""

    id: FactId
    topic: Annotated[str, Field(min_length=1, max_length=120, repr=False)]
    text: Annotated[str, Field(min_length=1, max_length=2_000, repr=False)]
    handling: FactHandling
    kind: FactKind = "fact"
    source_revision: Annotated[int, Field(ge=0)]
    source: Literal["fact_list_markdown", "human_confirmed"] | None = None
    verified_at: Annotated[str, Field(min_length=1, max_length=80)] | None = None
    section: ResumeSection | None = None
    order: Annotated[int, Field(ge=0)] | None = None

    @model_validator(mode="after")
    def verified_human_facts_have_timestamp(self) -> "ProfileFact":
        """Reject blank facts and require provenance for human-reviewed values."""

        if not self.topic.strip() or not self.text.strip():
            raise ValueError("profile_fact_empty")
        if self.source == "human_confirmed" and (
            not self.verified_at or not self.verified_at.strip()
        ):
            raise ValueError("human_fact_verification_missing")
        return self


class Profile(StrictModel):
    """表示本机画像合同；只有 answerable 事实可进入模型投影。"""

    schema_version: Literal[1]
    source: ProfileSource
    identity: ProfileIdentity
    keeps_contact: bool
    new_job_greeting: Annotated[str | None, Field(max_length=500, repr=False)] = None
    salary_floor_k: Annotated[int | None, Field(ge=1, repr=False)] = None
    preferences: Annotated[HrPreferences | None, Field(repr=False)] = None
    facts: Annotated[list[ProfileFact], Field(max_length=500)]

    @model_validator(mode="after")
    def new_job_greeting_is_single_line(self) -> "Profile":
        """拒绝空白或跨行的招呼覆盖值，保证可直接作为单条消息发送。"""

        value = self.new_job_greeting
        if value is not None and (not value.strip() or "\n" in value or "\r" in value):
            raise ValueError("profile_new_job_greeting_invalid")
        return self

    @model_validator(mode="after")
    def unique_fact_ids(self) -> "Profile":
        """拒绝重复稳定事实键，避免投影和审计指向不同事实。"""

        ids = [fact.id for fact in self.facts]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate_fact_id")
        if any(fact.source_revision > self.source.revision for fact in self.facts):
            raise ValueError("fact_revision_newer_than_profile")
        contact_id = re.compile(
            r"^(?:phone|phone_number|mobile|mobile_number|email|email_address|"
            r"contact_info|contact_details|wechat|wechat_id|qq|qq_number)$"
        )
        email = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.IGNORECASE)
        phone = re.compile(r"(?<!\d)(?:1[3-9]\d{9}|\+?1[ .()-]?\d{3}[ .()-]?\d{3}[ .-]?\d{4})(?!\d)")
        if any(contact_id.fullmatch(fact.id) or email.search(fact.text) or phone.search(fact.text)
               for fact in self.facts):
            raise ValueError("profile_contact_data_forbidden")
        return self


class ProjectedFact(StrictModel):
    """只承载允许进入模型上下文的事实键、主题、文本和版本。"""

    id: FactId
    topic: Annotated[str, Field(min_length=1, max_length=120, repr=False)]
    text: Annotated[str, Field(min_length=1, max_length=2_000, repr=False)]
    kind: FactKind = "fact"
    source_revision: Annotated[int, Field(ge=0)]


class DecisionMessage(StrictModel):
    """限制为一条消息的锚点、方向、类型和可选文本。"""

    key: Annotated[str, Field(min_length=1, max_length=160)]
    direction: Direction
    type: MessageKind
    text: Annotated[str | None, Field(max_length=20_000, repr=False)]
    origin: Literal["hr", "visible_outbound", "verified_outbound", "system", "unknown"] | None = None

    @model_serializer(mode="wrap")
    def omit_missing_origin(self, handler):
        """旧请求继续省略尚未提供的来源标记。"""

        value = handler(self)
        if self.origin is None:
            value.pop("origin", None)
        return value


class JobContext(StrictModel):
    """把关联职位作为与聊天消息分离的背景资料。"""

    title: Annotated[str | None, Field(max_length=500, repr=False)] = None
    company: Annotated[str | None, Field(max_length=500, repr=False)] = None
    description: Annotated[str | None, Field(max_length=2_000, repr=False)] = None

    @model_serializer(mode="wrap")
    def omit_empty_fields(self, handler):
        """职位上下文只序列化本次实际提供的字段。"""

        return {key: value for key, value in handler(self).items() if value is not None}


class ProcessingPointer(StrictModel):
    """将一次模型判断绑定到本轮正在处理的入站消息键。"""

    message_key: Annotated[str, Field(min_length=1, max_length=160)]


class HrDecisionRequest(StrictModel):
    """为 HR 意图模型提供最小 JSON 输入和程序绑定的版本信息。"""

    contract_version: Literal["hr_decision.v2"]
    prompt_version: Annotated[str, Field(min_length=1, max_length=80)]
    messages: Annotated[list[DecisionMessage], Field(max_length=200)]
    read_scope: Annotated[str, Field(min_length=1, max_length=120)]
    latest_tail_visible: bool | None
    missing_or_truncated: Annotated[list[str], Field(max_length=50)]
    profile_revision: Annotated[int, Field(ge=0)]
    identity: ProfileIdentity
    keeps_contact: bool
    facts: Annotated[list[ProjectedFact], Field(max_length=40)]
    disclosure_status: DisclosureStatus
    processing_pointer: ProcessingPointer
    job_context: JobContext | None = None
    preferences: DecisionPreferences | None = None

    @model_serializer(mode="wrap")
    def omit_missing_job_context(self, handler):
        """未关联职位或未配置本地偏好时保持旧请求 JSON 的字段集合。"""

        value = handler(self)
        if self.job_context is None:
            value.pop("job_context", None)
        if self.preferences is None:
            value.pop("preferences", None)
        return value

    @model_validator(mode="after")
    def projection_size_is_bounded(self) -> "HrDecisionRequest":
        """限制投影大小，并确保处理指针和事实键属于本次请求。"""

        if sum(len(fact.text) for fact in self.facts) > 3_000:
            raise ValueError("fact_projection_too_large")
        message_keys = [message.key for message in self.messages]
        if len(message_keys) != len(set(message_keys)):
            raise ValueError("duplicate_message_key")
        target = next(
            (message for message in self.messages
             if message.key == self.processing_pointer.message_key),
            None,
        )
        if target is None or target.direction != "inbound":
            raise ValueError("processing_pointer_invalid")
        fact_ids = [fact.id for fact in self.facts]
        if len(fact_ids) != len(set(fact_ids)):
            raise ValueError("duplicate_projected_fact_id")
        return self


class EvidenceCitation(StrictModel):
    """引用一条实际消息中的连续原文片段。"""

    message_key: Annotated[str, Field(min_length=1, max_length=160)]
    quote: Annotated[str, Field(min_length=1, max_length=500, repr=False)]


class HrDecisionOutput(StrictModel):
    """校验模型建议；字段中不包含授权、身份键或版本元数据。"""

    intent: Intent
    response_mode: ResponseMode
    sub_intents: Annotated[list[SubIntent], Field(max_length=7)]
    evidence: Annotated[list[EvidenceCitation], Field(max_length=40)]
    reply_text: Annotated[str, Field(max_length=1_000, repr=False)]
    human_reason: Annotated[str, Field(max_length=1_000, repr=False)]
    human_reason_codes: Annotated[list[HumanReasonCode], Field(max_length=20)]
    used_fact_keys: Annotated[list[FactId], Field(max_length=1)]
    missing_fact_keys: Annotated[list[FactId], Field(max_length=20)]

    @model_validator(mode="after")
    def unique_list_values(self) -> "HrDecisionOutput":
        """拒绝重复意图、证据、原因码或事实键。"""

        lists = (
            self.sub_intents,
            [(row.message_key, row.quote) for row in self.evidence],
            self.human_reason_codes,
            self.used_fact_keys,
            self.missing_fact_keys,
        )
        if any(len(rows) != len(set(rows)) for rows in lists):
            raise ValueError("duplicate_list_item")
        return self


class HoldingMessageRequest(StrictModel):
    """建立与语义决策分离的等待话术生成请求。"""

    contract_version: Literal["holding_message.v1"]
    prompt_version: Annotated[str, Field(min_length=1, max_length=80)]
    identity: ProfileIdentity
    human_reason_codes: Annotated[list[HumanReasonCode], Field(min_length=1, max_length=20)]

    @model_validator(mode="after")
    def unique_human_reason_codes(self) -> "HoldingMessageRequest":
        """Reject repeated handling labels in a holding-message request."""

        if len(self.human_reason_codes) != len(set(self.human_reason_codes)):
            raise ValueError("duplicate_human_reason_code")
        return self


class HoldingMessageOutput(StrictModel):
    """将等待话术限制为一个短文本字段。"""

    text: Annotated[str, Field(min_length=1, max_length=120, repr=False)]

    @model_validator(mode="after")
    def nonblank_text(self) -> "HoldingMessageOutput":
        """Reject a blank placeholder that merely passes the length constraint."""

        if not self.text.strip():
            raise ValueError("holding_text_empty")
        return self


class UiRecoveryCandidate(StrictModel):
    """表示程序从最新 XML 提取、可供模型选择的唯一控件候选。"""

    candidate_id: UiCandidateId
    role: UiControlRole
    label: Annotated[str | None, Field(min_length=1, max_length=120, repr=False)] = None


class UiRecoveryRequest(StrictModel):
    """为 UI 异常恢复模型提供页面证据、有界候选和允许的恢复意图。"""

    contract_version: Literal["ui_recovery.v1"]
    prompt_version: Annotated[str, Field(min_length=1, max_length=80)]
    expected_page: UiPageKind
    observed_page: UiPageKind
    candidates: Annotated[list[UiRecoveryCandidate], Field(min_length=1, max_length=24)]
    allowed_recovery_intents: Annotated[list[UiRecoveryIntent], Field(min_length=1, max_length=3)]
    visual_evidence_supplied: bool

    @model_validator(mode="after")
    def unique_candidates_and_intents(self) -> "UiRecoveryRequest":
        """拒绝重复候选键和重复允许意图，避免选择歧义。"""

        candidate_ids = [candidate.candidate_id for candidate in self.candidates]
        if len(candidate_ids) != len(set(candidate_ids)):
            raise ValueError("duplicate_ui_candidate_id")
        if len(self.allowed_recovery_intents) != len(set(self.allowed_recovery_intents)):
            raise ValueError("duplicate_recovery_intent")
        return self


class UiRecoveryPlan(StrictModel):
    """限定模型分类异常、选择一个已提供候选，或在无安全候选时明确停止。"""

    anomaly: UiAnomalyKind
    candidate_id: UiCandidateId | None
    recovery_intent: UiRecoveryIntent


class DeviceRecoveryRequest(StrictModel):
    """给设备异常恢复提供脱敏阶段、原因和程序允许动作白名单。"""

    contract_version: Literal["device_recovery.v1"]
    prompt_version: Annotated[str, Field(min_length=1, max_length=80)]
    stage: Annotated[str, Field(min_length=1, max_length=80)]
    failure_reason: Annotated[str, Field(min_length=1, max_length=80)]
    allowed_actions: Annotated[list[DeviceRecoveryAction], Field(min_length=1, max_length=4)]
    observed_page: UiPageKind
    visual_evidence_supplied: bool

    @model_validator(mode="after")
    def unique_actions(self) -> "DeviceRecoveryRequest":
        """拒绝重复动作，确保模型选择集合由程序唯一确定。"""

        if len(self.allowed_actions) != len(set(self.allowed_actions)):
            raise ValueError("duplicate_device_recovery_action")
        return self


class DeviceRecoveryPlan(StrictModel):
    """从本次程序提供的有限动作中选择一次恢复或停止。"""

    action: DeviceRecoveryAction


def validate_ui_recovery_plan(
    plan: UiRecoveryPlan,
    request: UiRecoveryRequest,
) -> None:
    """拒绝引用请求外候选、未允许意图或未绑定的停止计划。"""

    if plan.recovery_intent not in request.allowed_recovery_intents:
        raise ValueError("recovery_intent_not_allowed")
    if plan.anomaly == "anti_fraud_info_dialog":
        if plan.recovery_intent != "dismiss_dialog":
            raise ValueError("anti_fraud_dialog_intent_invalid")
    if plan.anomaly == "page_restored":
        if plan.recovery_intent != "stop" or plan.candidate_id is not None:
            raise ValueError("page_restored_plan_invalid")
    if plan.recovery_intent == "stop":
        if plan.candidate_id is not None:
            raise ValueError("stop_plan_must_not_select_candidate")
        return
    if plan.candidate_id is None:
        raise ValueError("recovery_candidate_required")
    candidate_ids = {candidate.candidate_id for candidate in request.candidates}
    if plan.candidate_id not in candidate_ids:
        raise ValueError("ui_candidate_not_supplied")
