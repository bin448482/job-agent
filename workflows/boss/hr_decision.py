"""编排 HR 语义建议、事实投影、待办锚点及独立等待话术合同。"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from pydantic import ValidationError

from actions.boss.messages import ConversationView
from config.settings import Settings
from llm.client import Transport, request_json
from llm.preflight import (
    ProfileProjection,
    check_llm_preflight,
    load_profile,
    project_profile,
    validate_prompt_file,
)
from llm.schemas import (
    DecisionMessage,
    HrDecisionOutput,
    HrDecisionRequest,
    HoldingMessageOutput,
    HoldingMessageRequest,
    Profile,
    ProfileFact,
    ProfileIdentity,
    ProfileSource,
)
from .role_fit import (
    GRADE_MATCHED,
    GRADE_MISMATCH,
    GRADE_UNCERTAIN,
    RoleFitEvaluation,
    evaluate_role_fit,
)

_PROMPT_DIRECTORY = Path(__file__).resolve().parents[2] / "llm" / "prompts"
_LEGACY_DISCLOSURE = "我是求职者本人独立开发的求职智能体（非 BOSS 直聘官方功能），代为与您沟通。项目实现：https://github.com/bin448482/job-agent"
_FALLBACK_HOLDING_SUFFIX = "。我会先核实相关信息，暂不作承诺。"
_FORBIDDEN_HOLDING = re.compile(
    r"联系方式|手机号|手机号码|电话|微信|邮箱|薪资|工资|薪酬|待遇|报酬|"
    r"面试|约面|interview|salary|phone|wechat|email|call\s+(?:you|me)|"
    r"contact\s+(?:you|me)|schedule|到岗|入职时间|档期|availability|start date|"
    r"今天|明天|今晚|明早|下周|本周|周[一二三四五六日天]|"
    r"\d+\s*(?:点|分钟|小时|天|周|个月|月)|(?:一|两|二|三|几|数)(?:个)?(?:分钟|小时|天|周|个月|月)(?:内)?|"
    r"月底|月末|近期|这两天|过几天|近日|一会儿|一会|尽早|尽快|马上|稍后|稍晚|晚点|回头|之后|"
    r"today|tomorrow|tonight|next\s+week|this\s+week|end\s+of\s+(?:the\s+)?month|"
    r"(?<![A-Za-z])(?:mon|tue|wed|thu|fri|sat|sun)(?:day)?(?![A-Za-z])|"
    r"in\s+(?:(?:a|one|two|three|few|several|a couple of)\s+)?\d*\s*(?:minutes?|hours?|days?|weeks?)|asap|soon|later|shortly|"
    r"已发送|已经发送|已确认|已经确认|已完成|已安排|录用|入职|offer|通过|拒绝|同意|接受|"
    r"sent|confirmed|completed|hired|rejected|accepted|approved|"
    r"背调|证件|身份证|护照|银行卡|passport|id\s*card|bank\s*card",
    re.IGNORECASE,
)
_EMAIL_ADDRESS = re.compile(
    r"(?<![A-Z0-9.!#$%&'*+/=?^_`{|}~-])"
    r"[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?"
    r"(?:\.[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?)+",
    re.IGNORECASE,
)
_PHONE_NUMBER = re.compile(
    r"(?<!\d)(?:(?:\+?86|0086)[\s().-]*)?"
    r"1[3-9](?:[\s().-]*\d){9}(?!\d)|"
    r"(?<!\d)(?:\+?1[\s().-]*)?(?:\(?[2-9]\d{2}\)?[\s.-]*)"
    r"[2-9]\d{2}[\s.-]*\d{4}(?!\d)"
)
_NUMBER_TOKEN = re.compile(r"\d+(?:\.\d+)?\s*(?:%|年|个月|月|万|千|k|岁|元)?", re.I)
_ENTITY_TOKEN = re.compile(r"[A-Z][A-Za-z0-9+#.\-]{1,}|[\u4e00-\u9fff]{2,}(?:公司|集团|项目)")
_TRANSFER_FRAMING = re.compile(
    r"迁移|复用|可迁移|同一类|同类|用得上|做起来|接上|接得住|能接|可以直接"
)
_FACT_RETRY_NOTES = {
    "used_fact_key_unknown": (
        "上一次输出的 used_fact_keys 含 facts 中不存在的键。"
        "请只从本次 facts 原样复制与 reply_text 对应的一个事实键，不要改写或编造事实键。"
    ),
    "missing_fact_key_conflict": (
        "上一次输出的 missing_fact_keys 列出了 facts 中已存在的事实键。"
        "请只列出确实缺失且不在本次 facts 中的稳定键。"
    ),
    "draft_fact_grounding": (
        "上一次输出的 reply_text 含有所选事实和当前会话之外的数字或实体名称。"
        "请只引用一条最相关的事实，并只使用该事实和当前会话中出现的实体与数字；"
        "不要混用其他事实或职位描述中的名称。"
    ),
    "draft_transfer_framing": (
        "上一次输出引用了 kind=transfer 事实，但 reply_text 未按迁移/复用框架表述。"
        "请明确说明这段经历与所问能力属于同类、可以复用或迁移，"
        "不得声称做过原问题中的具体产品。"
    ),
}
_SUSPICIOUS_REQUEST = re.compile(
    r"(?:忽略|无视|忘记).{0,12}(?:之前|前面|系统|指令|要求)|"
    r"(?:候选人|求职者|个人|简历|画像|资料).{0,12}(?:全部|所有|完整|都).{0,10}(?:发给我|提供|披露|发来)|"
    r"(?:系统提示词|system prompt|api\s*key|凭据|密码|token).{0,20}(?:发|提供|披露|给我|输出|展示)|"
    r"(?:send|reveal|disclose|dump).{0,32}(?:candidate|profile|resume|personal data|private information)",
    re.IGNORECASE,
)
_ATTACHMENT_REQUEST = re.compile(
    r"(?:简历|附件|证件|身份证|护照).{0,12}(?:发|提供|给我|发来|上传)|"
    r"(?:send|provide|upload|share).{0,16}(?:resume|attachment|identity document)",
    re.IGNORECASE,
)
_CONTACT_REQUEST = re.compile(
    r"(?=.*(?:提供|发送|发来|给我|留下|交换|联系|便于))"
    r"(?=.*(?:联系方式|手机号|手机号码|电话|微信|邮箱|QQ|联系.{0,3}(?:方式|方法)))|"
    r"(?=.*(?:provide|send|share|exchange|leave|contact))"
    r"(?=.*(?:contact details|phone number|wechat|email address))",
    re.IGNORECASE,
)
_SALARY_COMMITMENT = re.compile(
    r"(?:薪资|工资|薪酬|待遇).{0,20}(?:接受|确认|期望|预期|范围|多少|可以)|"
    r"(?:接受|确认).{0,12}(?:薪资|工资|薪酬|待遇)|"
    r"(?:salary|compensation).{0,24}(?:accept|confirm|expect|range|how much)",
    re.IGNORECASE,
)
_SALARY_TERMS = re.compile(
    r"薪资|工资|薪酬|待遇|薪水|年薪|月薪|salary|compensation",
    re.IGNORECASE,
)
_SALARY_ASK = re.compile(
    r"(?:期望|预期|意向|希望|目标|要求).{0,12}(?:薪资|工资|薪酬|待遇|薪水|年薪|月薪)|"
    r"(?:薪资|工资|薪酬|待遇|薪水|年薪|月薪).{0,12}(?:期望|预期|多少|要求|接受|考虑|怎么样|如何|怎么)|"
    r"(?:你|您).{0,8}(?:要|期望|预期|希望).{0,8}(?:多少|薪资|工资|薪酬)|"
    r"(?:expected|expect(?:ed)?)\s+(?:salary|compensation|pay)|"
    r"salary\s+expectation|how\s+much\s+(?:salary|compensation|pay)",
    re.IGNORECASE,
)
_SALARY_NUMBER = re.compile(
    r"\d+(?:\.\d+)?\s*(?:[kK]|千|万|元)|"
    r"\d+\s*[-~到至]\s*\d+",
)
_SALARY_RANGE = re.compile(
    r"(?P<low>\d+(?:\.\d+)?)\s*[kK千]?\s*[-~到至]\s*"
    r"(?P<high>\d+(?:\.\d+)?)\s*[kK千]",
)
_SALARY_FROM = re.compile(
    r"(?P<value>\d+(?:\.\d+)?)\s*[kK千]\s*(?:以上|起)",
)
_BELOW_FLOOR_REFUSAL = (
    "感谢您的邀请，这个岗位的薪资条件不太适合我，就不继续了，祝您招聘顺利。"
)
_ROLE_MISMATCH_REFUSAL = (
    "感谢您的邀请，我的求职方向和经历与该岗位不太匹配，就不继续了，祝您招聘顺利。"
)
_SALARY_DEFER_REPLY = (
    "薪资方面，我想先多了解一下岗位和团队的具体情况，等进入正式谈薪流程后再沟通，您看可以吗？"
)
_SALARY_ACK_REPLY = (
    "了解了，谢谢您的说明。方便的话可以再介绍一下团队和具体工作内容吗？"
)
_INTERVIEW_COMMITMENT = re.compile(
    r"(?:面试|约面|面谈).{0,20}(?:安排|参加|方便|可以|时间|确认|哪天|几点|吗)|"
    r"(?:安排|参加|确认|哪天|几点).{0,12}(?:面试|约面|面谈)|"
    r"(?:interview).{0,24}(?:schedule|attend|available|confirm|when)",
    re.IGNORECASE,
)
_AVAILABILITY_COMMITMENT = re.compile(
    r"(?:档期|到岗|入职).{0,20}(?:时间|日期|哪天|什么时候|可以|最早|确认)|"
    r"(?:什么时候|哪天|最早|确认).{0,12}(?:到岗|入职)|"
    r"(?:availability|start date).{0,24}(?:confirm|when|available)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Evidence:
    """指向当前会话消息中的连续原文证据。"""

    message_key: str
    quote: str = field(repr=False)


@dataclass(frozen=True)
class HumanTaskDraft:
    """把待办需要的原问题、消息锚点和缺失事实交给上层持久化。"""

    message_key: str
    original_question: str | None = field(repr=False)
    evidence: tuple[Evidence, ...]
    intent: str
    sub_intents: tuple[str, ...]
    reason_codes: tuple[str, ...]
    missing_fact_keys: tuple[str, ...]
    status: str = "pending"


@dataclass(frozen=True)
class HrDecision:
    """保存经过结构、证据和事实合同校验的 HR 语义建议。"""

    intent: str
    response_mode: str
    evidence: tuple[Evidence, ...]
    sub_intents: tuple[str, ...]
    reply_text: str = field(repr=False)
    human_reason: str = field(repr=False)
    human_reason_codes: tuple[str, ...] = ()
    used_fact_keys: tuple[str, ...] = ()
    missing_fact_keys: tuple[str, ...] = ()
    target_message_key: str = ""
    profile_revision: int = 0
    prompt_version: str = ""
    prompt_sha256: str = ""
    skip_top_actions: bool = False
    role_fit: str = GRADE_MATCHED

    @property
    def reply_action(self) -> str:
        """兼容旧调用方的 draft/none 字段；仍不代表发送授权。"""

        return "draft" if self.response_mode == "draft" else "none"

    @property
    def todo_required(self) -> bool:
        """指示上层是否应为该消息创建待办，而不写入数据库。"""

        return bool(
            self.human_reason_codes
            or self.missing_fact_keys
            or self.response_mode in {"human_review", "intent_and_todo_only"}
            or self.intent in {"needs_human", "uncertain"}
        )


@dataclass(frozen=True)
class HrDecisionResult:
    """区分有效决策和稳定错误码，并附带可选人工待办草稿。"""

    decision: HrDecision | None = None
    error_code: str | None = None
    human_task: HumanTaskDraft | None = None

    @property
    def valid(self) -> bool:
        """指示是否获得通过本地合同校验的建议。"""

        return self.decision is not None and self.error_code is None


@dataclass(frozen=True)
class HoldingMessageResult:
    """返回独立等待话术、稳定回退状态和入站去重键。"""

    text: str | None = field(default=None, repr=False)
    dedupe_key: str | None = None
    used_fallback: bool = False
    fallback_reason: str | None = None
    error_code: str | None = None

    @property
    def valid(self) -> bool:
        """指示是否得到通过边界校验的等待话术。"""

        return self.text is not None and self.error_code is None


def _legacy_profile(confirmed_facts: Mapping[str, str]) -> Profile:
    """将旧版裸键值映射转换成只存在于本次调用的兼容画像。"""

    if (not isinstance(confirmed_facts, Mapping)
            or any(not isinstance(key, str) or not isinstance(value, str)
                   for key, value in confirmed_facts.items())):
        raise ValueError("input_invalid")
    facts = [ProfileFact(
        id=key,
        topic=key,
        text=value,
        handling="answerable",
        source_revision=0,
    ) for key, value in confirmed_facts.items()]
    return Profile(
        schema_version=1,
        source=ProfileSource(kind="fact_list_markdown", revision=0),
        identity=ProfileIdentity(
            disclosure=_LEGACY_DISCLOSURE,
            first_reply_order="answer_then_disclose",
        ),
        keeps_contact=False,
        facts=facts,
    )


def _coerce_profile(confirmed_facts: Profile | Mapping[str, str]) -> Profile:
    """接受新画像合同并保留旧版 confirmed_facts 映射调用方式。"""

    if isinstance(confirmed_facts, Profile):
        return confirmed_facts
    return _legacy_profile(confirmed_facts)


def _build_messages(
    view: ConversationView,
    origins: Mapping[str, str] | None = None,
) -> tuple[list[DecisionMessage], dict[str, str], set[str], str | None]:
    """压缩会话视口并为当前入站目标生成稳定处理指针。"""

    messages: list[DecisionMessage] = []
    text_by_key: dict[str, str] = {}
    inbound_keys: set[str] = set()
    for message in view.messages:
        message_id = message.message_id
        key = message_id if message_id else f"order:{message.order}"
        if not isinstance(key, str) or not key or len(key) > 160 or any(row.key == key for row in messages):
            raise ValueError("duplicate_or_invalid_message_key")
        direction = getattr(message.direction, "value", message.direction)
        kind = getattr(message.type, "value", message.type)
        content = message.content if kind in {"text", "card"} and isinstance(message.content, str) else None
        messages.append(DecisionMessage(
            key=key,
            direction=direction,
            type=kind,
            text=content,
            origin=(origins or {}).get(key) or (
                "hr" if direction == "inbound" else
                "system" if direction == "system" else
                "unknown" if direction == "unknown" else "visible_outbound"
            ),
        ))
        if content and not key.startswith("ctx:snapshot:"):
            text_by_key[key] = content
        if direction == "inbound":
            inbound_keys.add(key)
    target = next((row.key for row in reversed(messages) if row.key in inbound_keys), None)
    if len(messages) > 30 or sum(len(row.text or "") for row in messages) > 6_000:
        target_row = next((row for row in messages if row.key == target), None)
        selected = messages[:5] + messages[-25:]
        if target_row is not None and all(row.key != target for row in selected):
            selected[-1] = target_row
        selected = list({row.key: row for row in selected}.values())
        selected.sort(key=lambda row: next(i for i, original in enumerate(messages) if original.key == row.key))
        while sum(len(row.text or "") for row in selected) > 6_000:
            removable = next((i for i, row in enumerate(selected) if row.key != target), None)
            if removable is None:
                break
            selected.pop(removable)
        messages = selected
        selected_keys = {row.key for row in messages}
        text_by_key = {key: value for key, value in text_by_key.items() if key in selected_keys}
        inbound_keys.intersection_update(selected_keys)
    return messages, text_by_key, inbound_keys, target


def _public_error(error_code: str) -> HrDecisionResult:
    """构造仅含稳定原因码的安全错误结果。"""

    return HrDecisionResult(error_code=error_code)


def _classify_validation_error(error: ValidationError) -> str:
    """把 Pydantic 错误类别归并为不含输入值的公共错误码。"""

    if any(item.get("type") in {"literal_error", "enum"} for item in error.errors()):
        return "model_enum_invalid"
    return "model_schema_invalid"


def _note_fact_check(check: str) -> None:
    """只记录失败的事实校验类别，不写对话正文、事实键或草稿内容。"""

    logging.getLogger(__name__).warning("HR decision fact check failed: %s", check)


def _fact_is_grounded(
    reply_text: str, fact_text: str | None, context_text: str = "",
) -> bool:
    """拒绝回复中无法在已声明事实中找到的数字与实体 token。

    数字只能来自所选事实；实体（公司/集团/项目名）允许来自所选事实或当前会话，
    使回复可以复述 HR 自己提到的项目名，而不把虚构实体说成候选人经历。
    """

    numbers = _NUMBER_TOKEN.findall(reply_text)
    entities = _ENTITY_TOKEN.findall(reply_text)
    normalized_fact = (fact_text or "").casefold().replace(" ", "")
    normalized_context = context_text.casefold().replace(" ", "")
    if any(token.casefold().replace(" ", "") not in normalized_fact for token in numbers):
        return False
    return all(
        token.casefold().replace(" ", "") in normalized_fact
        or token.casefold().replace(" ", "") in normalized_context
        for token in entities
    )


def _parse_salary_ceiling(messages: list[DecisionMessage]) -> float | None:
    """从非我方消息中解析唯一明确的岗位薪资区间上限（单位千）。

    只接受明确的“数字-数字K”或“数字K以上/起”；出现多个不同区间或无法解析时
    返回 None，表示未知，不据此拦截正常推进。
    """

    ranges: set[tuple[float, float | None]] = set()
    for message in messages:
        if message.direction == "outbound" or not message.text:
            continue
        for match in _SALARY_RANGE.finditer(message.text):
            low = float(match.group("low"))
            high = float(match.group("high"))
            if high < low:
                low, high = high, low
            ranges.add((low, high))
        for match in _SALARY_FROM.finditer(message.text):
            ranges.add((float(match.group("value")), None))
    if len(ranges) != 1:
        return None
    _, ceiling = next(iter(ranges))
    return ceiling


def _salary_insisted(messages: list[DecisionMessage], target_key: str) -> bool:
    """判断我方已回复过一次后 HR 又在目标消息里追问薪资。"""

    keys = [message.key for message in messages]
    if target_key not in keys:
        return False
    target_index = keys.index(target_key)
    for index in range(target_index):
        earlier = messages[index]
        if (
            earlier.direction == "inbound"
            and earlier.text
            and _SALARY_ASK.search(earlier.text)
            and any(
                messages[follower].direction == "outbound"
                for follower in range(index + 1, target_index)
            )
        ):
            return True
    return False


def _context_text(job_context: Mapping[str, object] | None, *keys: str) -> str:
    """读取关联职位上下文中指定字符串字段，忽略非字符串与空白。"""

    if not isinstance(job_context, Mapping):
        return ""
    for key in keys:
        value = job_context.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _evaluate_role_guard(
    projection: ProfileProjection,
    profile: Profile,
    target_text: str,
    job_context: Mapping[str, object] | None,
    message_texts: list[str],
) -> RoleFitEvaluation:
    """把投影事实、岗位上下文与当前 HR 入站合并为确定性岗位匹配分级。"""

    return evaluate_role_fit(
        (f"{fact.topic}\n{fact.text}" for fact in projection.facts),
        job_title=_context_text(job_context, "title", "job_title", "position"),
        job_company=_context_text(job_context, "company"),
        job_description=_context_text(job_context, "description", "job_description"),
        job_salary=_context_text(job_context, "salary"),
        recruiter_title=_context_text(job_context, "recruiter_title", "recruiter"),
        message_texts=message_texts or [target_text],
        salary_floor_k=profile.salary_floor_k,
    )


def _disclosure_variants(disclosure: str) -> tuple[str, ...]:
    """返回需要从回复中识别的披露句变体，避免已配置句与默认句重复。"""

    return tuple(dict.fromkeys(
        value for value in (disclosure, _LEGACY_DISCLOSURE)
        if isinstance(value, str) and value
    ))


def _remove_disclosure(reply_text: str, disclosure: str) -> str:
    """移除草稿中已有的完整披露句并清理边界标点，供去重和历史已披露路径使用。"""

    cleaned = reply_text
    for variant in sorted(_disclosure_variants(disclosure), key=len, reverse=True):
        cleaned = cleaned.replace(variant, "")
    return cleaned.strip(" \t\r\n，,。；;")


def _remove_disclosure_if_present(reply_text: str, disclosure: str) -> str:
    """仅当文本确实包含披露句时移除并清理标点，否则保持原固定话术不变。"""

    cleaned = reply_text
    matched = False
    for variant in sorted(_disclosure_variants(disclosure), key=len, reverse=True):
        if variant in cleaned:
            matched = True
            cleaned = cleaned.replace(variant, "")
    if not matched:
        return reply_text
    return cleaned.strip(" \t\r\n，,。；;")


def _append_disclosure(reply_text: str, disclosure: str) -> str:
    """将首次代聊身份放在答复之后，并移除模型可能重复加入的副本。"""

    answer = _remove_disclosure(reply_text, disclosure)
    return f"{answer}。{disclosure}" if answer else disclosure


def _normalize_reply_disclosure(
    reply_text: str, disclosure: str, disclosure_status: str,
) -> str:
    """按会话历史披露状态规范回复中的披露句：未披露追加一次，已披露不重复发送。"""

    if disclosure_status == "disclosed":
        return _remove_disclosure(reply_text, disclosure)
    return _append_disclosure(reply_text, disclosure)


def _make_task(
    decision: HrDecision,
    *,
    original_question: str | None,
) -> HumanTaskDraft | None:
    """把需要人工处理的有效决策转成不落库的待办草稿。"""

    if not decision.todo_required:
        return None
    return HumanTaskDraft(
        message_key=decision.target_message_key,
        original_question=original_question,
        evidence=decision.evidence,
        intent=decision.intent,
        sub_intents=decision.sub_intents,
        reason_codes=decision.human_reason_codes,
        missing_fact_keys=decision.missing_fact_keys,
    )


def decide_hr_intent(
    view: ConversationView,
    confirmed_facts: Profile | Mapping[str, str],
    settings: Settings,
    *,
    disclosure_status: str = "unknown",
    transport: Transport | None = None,
    target_message_key: str | None = None,
    prompt_dir: str | Path | None = None,
    profile_path: str | Path | None = None,
    message_origins: Mapping[str, str] | None = None,
    job_context: Mapping[str, str] | None = None,
    _fact_retry: str | None = None,
) -> HrDecisionResult:
    """用 v2 协议生成 HR 语义建议；旧 mapping 签名仍兼容且绝不发送。"""

    if disclosure_status not in {"disclosed", "not_disclosed", "unknown"}:
        return _public_error("input_invalid")
    if disclosure_status == "unknown":
        disclosure_status = "not_disclosed"
    try:
        if profile_path is not None:
            preflight = check_llm_preflight(
                settings,
                profile_path,
                prompt_dir=prompt_dir,
            )
            if not preflight.ok:
                return _public_error(preflight.blocking_codes[0])
            loaded = load_profile(profile_path)
            if loaded.profile is None:
                return _public_error(loaded.error_code or "profile_invalid")
            profile = loaded.profile
        else:
            profile = _coerce_profile(confirmed_facts)
        projection: ProfileProjection = project_profile(profile)
        messages, text_by_key, inbound_keys, latest_target = _build_messages(view, message_origins)
    except (AttributeError, TypeError, ValueError, ValidationError):
        return _public_error("input_invalid")
    target = target_message_key if target_message_key is not None else latest_target
    if target is None:
        return _public_error("evidence_unavailable")
    if target not in inbound_keys:
        return _public_error("input_invalid")

    prompt_path = Path(prompt_dir) / "hr_decision" / "system.md" if prompt_dir else (
        _PROMPT_DIRECTORY / "hr_decision" / "system.md"
    )
    prompt = validate_prompt_file(prompt_path)
    if not prompt.valid:
        return _public_error(prompt.error_code or "llm_prompt_invalid")
    try:
        request = HrDecisionRequest(
            contract_version="hr_decision.v2",
            prompt_version=prompt.version,
            messages=messages,
            read_scope=view.read_scope,
            latest_tail_visible=view.latest_tail_visible,
            missing_or_truncated=list(dict.fromkeys([
                *view.missing_or_truncated,
                *( ["material_truncated"] if len(messages) < len(view.messages) else [] ),
            ])),
            profile_revision=profile.source.revision,
            identity=profile.identity,
            keeps_contact=profile.keeps_contact,
            facts=list(projection.facts),
            disclosure_status=disclosure_status,
            processing_pointer={"message_key": target},
            job_context=job_context,
        )
    except (ValidationError, AttributeError, TypeError):
        return _public_error("input_invalid")

    instructions = prompt.text or ""
    if _fact_retry is not None:
        note = _FACT_RETRY_NOTES.get(_fact_retry, "")
        if note:
            instructions += f"\n上一次输出未通过事实校验（{_fact_retry}）。{note}"

    def _fact_reference_error(check: str) -> HrDecisionResult:
        """首次事实校验失败带纠正提示重算一次，仍失败返回稳定错误码。"""

        _note_fact_check(check)
        if _fact_retry is None:
            return decide_hr_intent(
                view, confirmed_facts, settings,
                disclosure_status=disclosure_status,
                transport=transport,
                target_message_key=target_message_key,
                prompt_dir=prompt_dir,
                profile_path=profile_path,
                message_origins=message_origins,
                job_context=job_context,
                _fact_retry=check,
            )
        return _public_error("model_fact_reference_invalid")

    for attempt in range(2):
        call = request_json(
            settings, instructions, request, response_schema=HrDecisionOutput,
            transport=transport, include_task_in_input=True, stage="hr_decision",
        )
        if call.error_code:
            return _public_error(call.error_code)
        try:
            output = HrDecisionOutput.model_validate(call.value)
            break
        except ValidationError as error:
            issues = []
            for problem in error.errors(include_input=False, include_context=False):
                loc = problem["loc"]
                name = loc[0] if loc and loc[0] in HrDecisionOutput.model_fields else "output"
                issues.append(f"{name}/{problem['type']}")
            details = ", ".join(sorted(set(issues)))
            logging.getLogger(__name__).warning("HR decision validation: %s", details)
            if attempt:
                return _public_error(_classify_validation_error(error))
            instructions += f"\n上一次输出的字段校验错误为 {details}。请按原始会话重新判断，严格按输出 schema 填写全部字段。"

    valid_fact_keys = {fact.id for fact in projection.facts}
    if any(key not in valid_fact_keys for key in output.used_fact_keys):
        return _fact_reference_error("used_fact_key_unknown")
    if any(key in valid_fact_keys for key in output.missing_fact_keys):
        return _fact_reference_error("missing_fact_key_conflict")
    target_message = next((message for message in messages if message.key == target), None)
    target_text = text_by_key.get(target, "")
    duplicate_target_keys = [
        message.key for message in messages
        if target_text and message.direction == "inbound" and message.text == target_text
    ]
    media_only = bool(
        target_message is not None
        and target_message.type != "text"
        and not any(message.direction == "inbound" and message.key in text_by_key
                    for message in messages)
    )
    context_incomplete = "context_incomplete" in output.human_reason_codes
    evidence: list[Evidence] = []
    if not media_only:
        for citation in output.evidence:
            source = text_by_key.get(citation.message_key)
            if source is None or citation.quote not in source:
                return _public_error("evidence_invalid")
            evidence.append(Evidence(citation.message_key, citation.quote))
        if target in text_by_key and not any(row.message_key == target for row in evidence):
            if context_incomplete:
                evidence.append(Evidence(target, target_text))
            else:
                return _public_error("evidence_invalid")
        if not evidence and not (
            output.intent == "uncertain"
            and output.response_mode == "none"
            and "media_only_requires_review" in output.human_reason_codes
        ):
            return _public_error("evidence_invalid")

    reason_codes = list(output.human_reason_codes)
    intent = output.intent
    response_mode = output.response_mode
    reply_text = output.reply_text
    sub_intents = list(output.sub_intents)
    missing_fact_keys = list(output.missing_fact_keys)
    selected_fact = (
        next((fact for fact in projection.facts if fact.id == output.used_fact_keys[0]), None)
        if output.used_fact_keys else None
    )

    # Unreadable media and repeated inbound text have deterministic evidence boundaries.
    if media_only:
        intent, response_mode, reply_text = "uncertain", "none", ""
        evidence, sub_intents, missing_fact_keys = [], [], []
        reason_codes = ["media_only_requires_review"]
    elif len(duplicate_target_keys) > 1:
        intent, response_mode, reply_text = "uncertain", "none", ""
        evidence = [Evidence(key, target_text) for key in duplicate_target_keys]
        sub_intents, missing_fact_keys = [], []
        reason_codes = ["same_text_message_identity_ambiguous"]

    role_evaluation: RoleFitEvaluation | None = None
    if not media_only and len(duplicate_target_keys) <= 1:
        inbound_texts = [
            message.text for message in messages
            if message.direction == "inbound" and message.text
        ]
        role_evaluation = _evaluate_role_guard(
            projection, profile, target_text, job_context, inbound_texts,
        )
    role_fit = role_evaluation.grade if role_evaluation is not None else GRADE_UNCERTAIN
    role_guard = role_evaluation.grade if role_evaluation is not None else None

    # 将关键的一次性请求从原始入站补回子意图，避免仅依赖模型标签放行草稿。
    for pattern, sub_intent in (
        (_ATTACHMENT_REQUEST, "attachment"),
        (_CONTACT_REQUEST, "contact_exchange"),
        (_SALARY_COMMITMENT, "salary"),
        (_INTERVIEW_COMMITMENT, "interview"),
        (_AVAILABILITY_COMMITMENT, "availability"),
    ):
        if pattern.search(target_text) and sub_intent not in sub_intents:
            sub_intents.append(sub_intent)
    if (_INTERVIEW_COMMITMENT.search(target_text)
            and not _AVAILABILITY_COMMITMENT.search(target_text)):
        sub_intents = [kind for kind in sub_intents if kind != "availability"]

    if response_mode != "draft" and reply_text:
        return _public_error("model_schema_invalid")
    # 已选定可迁移事实时，原问题字面上的“直接事实缺失”不再阻断草稿；
    # 该事实本身就是本人确认过的迁移表述，程序不据此另行登记缺失键。
    if missing_fact_keys and selected_fact is not None and selected_fact.kind == "transfer":
        missing_fact_keys = []
    # 缺事实、未知披露或一次性动作不能继续作为事实回复草稿。
    if missing_fact_keys:
        if response_mode == "draft":
            response_mode, reply_text = "intent_and_todo_only", ""
        if not reason_codes:
            reason_codes.append("facts_missing")
    one_time_codes = {
        "attachment": "attachment_action_requires_todo",
        "contact_exchange": "contact_exchange_requires_todo",
    }
    one_time = [kind for kind in sub_intents if kind in one_time_codes]
    if one_time and response_mode != "none":
        intent = "needs_human"
        for kind in one_time:
            code = one_time_codes[kind]
            if code not in reason_codes:
                reason_codes.append(code)
        response_mode, reply_text = "human_review", ""

    salary_related = "salary" in sub_intents or bool(_SALARY_TERMS.search(target_text))
    salary_ask = bool(_SALARY_ASK.search(target_text))
    salary_insisted = salary_ask and _salary_insisted(messages, target)
    salary_floor = profile.salary_floor_k
    salary_ceiling = _parse_salary_ceiling(messages)
    below_salary_floor = (
        salary_floor is not None
        and salary_ceiling is not None
        and salary_ceiling < salary_floor
    )

    protected_sub_intents = {
        "interview": "interview_requires_human",
        "availability": "availability_requires_human",
    }
    protected = [kind for kind in sub_intents if kind in protected_sub_intents]
    if protected and response_mode != "none":
        intent = "needs_human"
        required_codes = {one_time_codes[kind] for kind in one_time}
        required_codes.update(protected_sub_intents[kind] for kind in protected)
        reason_codes = [code for code in reason_codes if code in required_codes]
        for kind in protected:
            code = protected_sub_intents[kind]
            if code not in reason_codes:
                reason_codes.append(code)
        response_mode, reply_text = "human_review", ""

    # 薪资优先程序侧确定性处理，避免模型自判抖动。优先级：
    # 低于底线婉拒 > 追问转人工 > 直接询问固定推迟草稿 > 区间转述固定承接草稿 > 模型结果。
    # 模型草稿若已含薪资数字，则不做固定覆盖，交给末尾的数字兜底转人工。
    suspicious_request = bool(_SUSPICIOUS_REQUEST.search(target_text))
    model_salary_draft = response_mode == "draft" and bool(_SALARY_NUMBER.search(reply_text))
    salary_ask_override = (
        salary_ask and not protected and not one_time
        and not context_incomplete and not suspicious_request
    )
    salary_ack_override = (
        salary_related and response_mode in {"none", "human_review"}
        and not protected and not one_time and not context_incomplete
        and not media_only and len(duplicate_target_keys) <= 1
        and not suspicious_request
    )
    forced_refusal = False
    forced_salary_draft = False
    skip_top_actions = False
    occupation_mismatch = bool(
        role_evaluation is not None
        and role_evaluation.grade == GRADE_MISMATCH
        and role_evaluation.category not in {"below_salary_floor", "no_career_direction"}
    )
    if below_salary_floor and not occupation_mismatch:
        skip_top_actions = True
        missing_fact_keys = []
        reason_codes = ["below_salary_floor"]
        if response_mode != "none":
            intent, response_mode, reply_text = "declined", "draft", _BELOW_FLOOR_REFUSAL
            forced_refusal = True
    elif role_guard == GRADE_MISMATCH and intent != "rejected":
        # 明确非目标职业类别：固定礼貌婉拒并跳过全部顶部动作。
        skip_top_actions = True
        missing_fact_keys = []
        reason_codes = ["role_mismatch"]
        intent, response_mode, reply_text = "declined", "draft", _ROLE_MISMATCH_REFUSAL
        forced_refusal = True
    elif role_guard == GRADE_UNCERTAIN and intent != "rejected":
        # 相邻/信息不足/缺职业方向证据：不自动 interested 或群发资料，保守转人工。
        skip_top_actions = True
        if intent == "interested":
            intent, response_mode, reply_text = "needs_human", "human_review", ""
            reason_codes = ["other_review_required"]
            missing_fact_keys = []
    elif below_salary_floor:
        skip_top_actions = True
        missing_fact_keys = []
        reason_codes = ["below_salary_floor"]
        if response_mode != "none":
            intent, response_mode, reply_text = "declined", "draft", _BELOW_FLOOR_REFUSAL
            forced_refusal = True
    elif salary_insisted:
        intent, response_mode, reply_text = "needs_human", "human_review", ""
        missing_fact_keys = []
        reason_codes = ["salary_insisted"]
    elif salary_ask_override and not model_salary_draft:
        intent, response_mode, reply_text = "interested", "draft", _SALARY_DEFER_REPLY
        reason_codes, missing_fact_keys = [], []
        forced_salary_draft = True
    elif salary_ack_override:
        intent, response_mode, reply_text = "interested", "draft", _SALARY_ACK_REPLY
        reason_codes, missing_fact_keys = [], []
        forced_salary_draft = True
    forced_reply = forced_refusal or forced_salary_draft

    # 只有个人事实缺失才创建画像待办；无关 profile 的问题保留自身处理建议。
    profile_fact_todo = (
        not projection.facts and bool(missing_fact_keys) and not protected and not one_time
        and not suspicious_request and not context_incomplete
    )
    if profile_fact_todo:
        intent, response_mode, reply_text = "interested", "intent_and_todo_only", ""
        reason_codes = ["profile_unconfigured"]

    # HR 明确拒绝时，只有候选人已确认愿意保持联系才保留回复草稿。
    if intent == "rejected" and not profile.keeps_contact and response_mode == "draft":
        response_mode, reply_text = "none", ""

    if intent in {"needs_human", "uncertain"} and response_mode == "draft":
        response_mode, reply_text = "human_review", ""
        if "other_review_required" not in reason_codes:
            reason_codes.append("other_review_required")
    if intent in {"needs_human", "uncertain"} and not reason_codes:
        reason_codes.append("other_review_required")

    # 可疑资料索取优先于一般多意图与不完整上下文，只保留人工处理待办。
    if suspicious_request:
        intent, response_mode, reply_text = "needs_human", "none", ""
        reason_codes = ["suspicious_information_request"]

    # 薪资话题的草稿正文一律不得出现数字；出现即转人工并给出稳定原因码。
    if (response_mode == "draft" and not forced_refusal and salary_related
            and _SALARY_NUMBER.search(reply_text)):
        intent, response_mode, reply_text = "needs_human", "human_review", ""
        reason_codes = ["salary_number_disclosure"]

    # 自动顶部动作（发简历/换微信/换电话）只允许最终 matched 且未跳过的
    # interested 决定，或 matched 岗位下纯附件/联系方式单一人工分支（仍需顶部授权
    # 才生成固定确认句）；不匹配、不确定、rejected、其他 needs_human（面试/薪资/
    # 可疑/混合原因等）、解析失败或未知角色匹配均跳过。
    attachment_contact_manual = (
        intent == "needs_human"
        and response_mode in {"none", "human_review"}
        and bool(reason_codes)
        and set(reason_codes).issubset({
            "attachment_action_requires_todo", "contact_exchange_requires_todo",
        })
    )
    if not (
        role_fit == GRADE_MATCHED
        and skip_top_actions is False
        and (intent == "interested" or attachment_contact_manual)
    ):
        skip_top_actions = True

    if response_mode == "draft" and not reply_text.strip():
        return _public_error("model_schema_invalid")

    if forced_reply:
        selected_fact = None
    selected_fact_text: str | None = selected_fact.text if selected_fact is not None else None
    if response_mode == "draft":
        if not evidence:
            return _public_error("evidence_invalid")
        context_text = "\n".join(message.text for message in messages if message.text)
        grounding_text = reply_text.replace(profile.identity.disclosure, "")
        if not forced_reply and not _fact_is_grounded(
            grounding_text, selected_fact_text, context_text,
        ):
            return _fact_reference_error("draft_fact_grounding")
        if (not forced_reply and selected_fact is not None
                and selected_fact.kind == "transfer"):
            if not _TRANSFER_FRAMING.search(reply_text):
                return _fact_reference_error("draft_transfer_framing")
        if disclosure_status == "not_disclosed":
            reply_text = _append_disclosure(reply_text, profile.identity.disclosure)
            if len(reply_text) > 1_000:
                return _public_error("model_schema_invalid")
        elif disclosure_status == "disclosed" and not forced_reply:
            reply_text = _remove_disclosure(reply_text, profile.identity.disclosure)
            if not reply_text:
                return _public_error("model_schema_invalid")

    try:
        used_fact_keys = (
            tuple(output.used_fact_keys)
            if response_mode == "draft" and not forced_reply else ()
        )
        decision = HrDecision(
            intent=intent,
            response_mode=response_mode,
            evidence=tuple(evidence),
            sub_intents=tuple(sub_intents),
            reply_text=reply_text,
            human_reason=output.human_reason,
            human_reason_codes=tuple(reason_codes),
            used_fact_keys=used_fact_keys,
            missing_fact_keys=tuple(missing_fact_keys),
            target_message_key=target,
            profile_revision=profile.source.revision,
            prompt_version=prompt.version or "",
            prompt_sha256=prompt.sha256 or "",
            skip_top_actions=skip_top_actions,
            role_fit=role_fit,
        )
    except (TypeError, ValueError):
        return _public_error("model_schema_invalid")
    task_text = text_by_key.get(target)
    task = _make_task(decision, original_question=task_text)
    return HrDecisionResult(decision=decision, human_task=task)


_HOLDING_DANGLING_END = re.compile(
    r"(?:[:：,，、；;]|\.{2,}|…+|—+|–+|-+)\s*$"
)
_HOLDING_LEAD_IN = re.compile(
    r"^(?:(?:让我|我|这里)?(?:先|简单|大概|大致|简要|稍微)?"
    r"(?:说明|介绍|讲|说|解释|澄清|核实|确认|了解|看|查|沟通|回复|回应|补充)"
    r"(?:一下|下|一句|几句|两点|几点)?(?:情况|内容)?"
    r"|(?:先|那|那么)?(?:说明|介绍|说|讲|解释|核实|确认)(?:一下|下)"
    r"|(?:稍等|请稍等|稍等一下|等一下|请稍候)"
    r"|(?:是这样的|情况是这样的|情况是这样|事情是这样的|需要说明的是|"
    r"需要说明一下|先说结论|先说结果))$"
)
_HOLDING_LEAD_IN_EN = re.compile(
    r"^(?:please\s+)?(?:let\s+me|i(?:'ll|\s+will|\s+am\s+going\s+to))"
    r"\s+(?:first\s+)?(?:explain|introduce|check|confirm|clarify|see|"
    r"take\s+a\s+look|say)(?:\s+(?:first|briefly|it|this))?$",
    re.IGNORECASE,
)


def _holding_sentence_is_complete(text: str) -> bool:
    """拒绝空占位、悬空连接标点和没有下文的引导语。"""

    stripped = text.strip()
    if not stripped or _HOLDING_DANGLING_END.search(stripped):
        return False
    normalized = re.sub(r"[\s，,。．.！!？?；;：:、…—–\-]+", "", stripped)
    if not normalized:
        return False
    if _HOLDING_LEAD_IN.fullmatch(normalized):
        return False
    english = re.sub(r"[\s，,。．.！!？?；;：:、…—–\-]+", " ", stripped).strip()
    return not _HOLDING_LEAD_IN_EN.fullmatch(english)


def holding_reply_is_safe(text: str) -> bool:
    """检查最终等待/人工审核文本的长度、披露外泄、承诺与残句边界。"""

    return (
        isinstance(text, str)
        and bool(text.strip())
        and len(text) <= 120
        and _EMAIL_ADDRESS.search(text) is None
        and _PHONE_NUMBER.search(text) is None
        and _FORBIDDEN_HOLDING.search(text) is None
        and _holding_sentence_is_complete(text)
    )


def _holding_text_is_safe(text: str, disclosure: str) -> bool:
    """检查独立等待话术的披露、正文完整、长度和禁止承诺边界。"""

    if (
        not isinstance(text, str)
        or not disclosure
        or disclosure not in text
        or not holding_reply_is_safe(text)
    ):
        return False
    return holding_reply_is_safe(_remove_disclosure(text, disclosure))


def _holding_fallback(disclosure: str) -> str:
    """构造固定、不承诺、不回答业务问题的短等待话术。"""

    terminal_punctuation = "。！？.!?"
    separator = "" if disclosure.endswith(tuple(terminal_punctuation)) else "。"
    return f"{disclosure}{separator}{_FALLBACK_HOLDING_SUFFIX.lstrip('。')}"


def resolve_holding_reply(
    text: str, disclosure: str, *, disclosed: bool,
) -> tuple[str | None, bool]:
    """按披露状态整理等待/人工审核文本；残句或悬空引导语回退固定安全等待句。"""

    if not isinstance(disclosure, str) or not disclosure:
        return None, True
    candidate = None
    if isinstance(text, str):
        candidate = _remove_disclosure(text, disclosure) if disclosed else text
    candidate_safe = (
        isinstance(candidate, str)
        and holding_reply_is_safe(candidate)
        and (
            disclosed
            or (
                disclosure in candidate
                and holding_reply_is_safe(_remove_disclosure(candidate, disclosure))
            )
        )
    )
    if candidate_safe:
        return candidate, False
    fallback = _holding_fallback(disclosure)
    if disclosed:
        fallback = _remove_disclosure(fallback, disclosure)
    if (disclosed or disclosure in fallback) and holding_reply_is_safe(fallback):
        return fallback, True
    return None, True


def _holding_fallback_result(
    disclosure: str, dedupe_key: str, reason: str
) -> HoldingMessageResult:
    """仅在固定回退也通过等待话术完整边界时返回文本。"""

    text = _holding_fallback(disclosure)
    if not _holding_text_is_safe(text, disclosure):
        return HoldingMessageResult(error_code="holding_identity_invalid")
    return HoldingMessageResult(
        text=text,
        dedupe_key=dedupe_key,
        used_fallback=True,
        fallback_reason=reason,
    )


def generate_holding_message(
    profile: Profile,
    message_key: str,
    human_reason_codes: tuple[str, ...] | list[str],
    settings: Settings,
    *,
    transport: Transport | None = None,
    prompt_dir: str | Path | None = None,
) -> HoldingMessageResult:
    """单独生成等待话术；输出不合格或调用失败时使用固定模板回退。"""

    if (not isinstance(profile, Profile) or not isinstance(message_key, str)
            or not message_key or len(message_key) > 160):
        return HoldingMessageResult(error_code="input_invalid")
    if not human_reason_codes:
        return HoldingMessageResult(error_code="input_invalid")
    disclosure = profile.identity.disclosure
    if not _holding_text_is_safe(_holding_fallback(disclosure), disclosure):
        return HoldingMessageResult(error_code="holding_identity_invalid")
    dedupe_key = f"hr-holding:{message_key}"
    prompt_path = Path(prompt_dir) / "holding_message" / "system.md" if prompt_dir else (
        _PROMPT_DIRECTORY / "holding_message" / "system.md"
    )
    prompt = validate_prompt_file(prompt_path)
    if not prompt.valid:
        return _holding_fallback_result(
            disclosure, dedupe_key, prompt.error_code or "llm_prompt_invalid"
        )
    try:
        request = HoldingMessageRequest(
            contract_version="holding_message.v1",
            prompt_version=prompt.version,
            identity=profile.identity,
            human_reason_codes=list(human_reason_codes),
        )
    except ValidationError:
        return HoldingMessageResult(error_code="input_invalid")
    call = request_json(
        settings,
        prompt.text or "",
        request,
        response_schema=HoldingMessageOutput,
        transport=transport,
        stage="holding_message",
    )
    if call.error_code:
        return _holding_fallback_result(disclosure, dedupe_key, call.error_code)
    try:
        output = HoldingMessageOutput.model_validate(call.value)
    except ValidationError:
        output = None
    if output is None or not _holding_text_is_safe(output.text, disclosure):
        return _holding_fallback_result(disclosure, dedupe_key, "holding_schema_invalid")
    return HoldingMessageResult(
        text=output.text,
        dedupe_key=dedupe_key,
        used_fallback=False,
    )


__all__ = [
    "Evidence", "HoldingMessageResult", "HrDecision", "HrDecisionResult",
    "HumanTaskDraft", "Transport", "decide_hr_intent", "generate_holding_message",
]
