"""用 Pydantic v2 定义 HR 决策、LLM 请求、画像及等待话术合同。"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Intent = Literal["rejected", "declined", "interested", "needs_human", "uncertain"]
ResponseMode = Literal[
    "draft", "none", "human_review", "intent_and_todo_only", "decision_pending"
]
SubIntent = Literal[
    "attachment", "contact_exchange", "interview", "salary", "job_details",
    "availability", "other",
]
HumanReasonCode = Literal[
    "profile_unconfigured", "interview_requires_human", "salary_requires_human",
    "availability_requires_human",
    "attachment_action_requires_todo", "contact_exchange_requires_todo",
    "disclosure_history_unknown", "same_text_message_identity_ambiguous",
    "suspicious_information_request", "media_only_requires_review",
    "context_incomplete", "facts_missing", "other_review_required",
]
FactHandling = Literal["answerable", "internal_only", "needs_human"]
DisclosureStatus = Literal["disclosed", "not_disclosed", "unknown"]
Direction = Literal["inbound", "outbound", "system", "unknown"]
MessageKind = Literal["text", "card", "image", "voice", "unknown"]

FactId = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[a-z][a-z0-9_]*$")]
ShortText = Annotated[str, Field(min_length=1, max_length=2_000)]
KeyList = Annotated[list[FactId], Field(max_length=40)]


class StrictModel(BaseModel):
    """拒绝未知字段和隐式类型转换的基础协议模型。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class ProfileSource(StrictModel):
    """标记画像事实清单来源与单调版本。"""

    kind: Literal["fact_list_markdown"]
    revision: Annotated[int, Field(ge=0)]


class ProfileIdentity(StrictModel):
    """声明首次回复中的代聊身份披露文本及固定排列顺序。"""

    disclosure: Annotated[str, Field(min_length=1, max_length=80, repr=False)]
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
    source_revision: Annotated[int, Field(ge=0)]
    source: Literal["fact_list_markdown", "human_confirmed"] | None = None
    verified_at: Annotated[str, Field(min_length=1, max_length=80)] | None = None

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
    facts: Annotated[list[ProfileFact], Field(max_length=500)]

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
    source_revision: Annotated[int, Field(ge=0)]


class DecisionMessage(StrictModel):
    """限制为一条消息的锚点、方向、类型和可选文本。"""

    key: Annotated[str, Field(min_length=1, max_length=160)]
    direction: Direction
    type: MessageKind
    text: Annotated[str, Field(max_length=8_000, repr=False)] | None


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
