"""开始沟通、校验输入草稿并发送文本与核对新增出站消息。"""

from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from hashlib import sha256
from typing import TYPE_CHECKING, Any, Callable

from actions.device.interface import DeviceError

from .. import navigation
from .._xml import _all_labels, _parse_bounds
from ..types import BossActionError, PageKind, PageState
from .chat import (
    _company_from_subtitle, _header_text, _message_direction, _message_nodes,
    _verify_chat_identity, _view_from_xml,
)
from .models import (
    ConversationRef, ConversationStartResult, Message, MessageDirection,
    MessageType, SendTextResult,
)
from .runtime import _error, _read_page, _remaining

if TYPE_CHECKING:
    from ..actions import BossActions


# 点击“继续沟通”后客户端可能先切到旧会话，再异步弹出新职位确认框；只复查一次。
_CONVERSATION_DIALOG_SETTLE_S = 0.8


def _button_targets(
    root: ET.Element, labels: set[str]
) -> tuple[tuple[str, tuple[int, int, int, int]], ...]:
    """每个目标标签只保留最小可点击控件，避免容器被当作额外按钮。"""

    candidates: list[tuple[str, ET.Element, tuple[int, int, int, int]]] = []
    for node in root.iter():
        if node.attrib.get("visible-to-user", "true").casefold() == "false":
            continue
        if node.attrib.get("clickable", "").casefold() != "true":
            continue
        bounds = _parse_bounds(node.attrib.get("bounds"))
        if bounds is None:
            continue
        candidates.extend((label, node, bounds) for label in labels if label in _all_labels(node))

    targets: set[tuple[str, tuple[int, int, int, int]]] = set()
    for label, node, bounds in candidates:
        descendants = tuple(node.iter())
        if any(
            other_label == label and other_node is not node and other_node in descendants
            and (other_bounds[2] - other_bounds[0]) * (other_bounds[3] - other_bounds[1])
                < (bounds[2] - bounds[0]) * (bounds[3] - bounds[1])
            for other_label, other_node, other_bounds in candidates
        ):
            continue
        targets.add((label, bounds))
    return tuple(sorted(targets))


def _tap_node(
    actions: BossActions,
    bounds: tuple[int, int, int, int],
    page: PageState,
    deadline: float,
    operation_id: str,
) -> None:
    """校验控件位置并通过公共设备接口只执行一次点击。"""

    left, top, right, bottom = bounds
    try:
        size = actions._cached_screen_size(
            timeout_s=_remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
        if not (0 <= left < right <= size.width and 0 <= top < bottom <= size.height):
            raise _error(actions, "target_out_of_bounds", operation_id, page)
        actions.device.tap(
            (left + right) // 2, (top + bottom) // 2,
            timeout_s=_remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
    except DeviceError as error:
        raise _error(actions, error.reason, operation_id, page, device_error=error) from error


def _confirm_conversation_dialog(
    actions: BossActions,
    page: PageState,
    xml: str | None,
    mode: str,
    *,
    deadline: float,
    operation_id: str,
) -> tuple[PageState, str | None, str]:
    """识别并确认“已沟通/新职位继续沟通”提示，返回确认后的页面与沟通模式。

    非此类弹窗原样返回；提示文案不认识或确认按钮不唯一时按已点击后的
    可能副作用失败，保留现场不猜坐标。
    """

    if page.kind != PageKind.DIALOG or xml is None:
        return page, xml, mode
    dialog = ET.fromstring(xml)
    dialog_text = " ".join(_all_labels(dialog))
    normalized_dialog = "".join(dialog_text.casefold().split())
    new_job_confirmation = (
        "新职位" in normalized_dialog
        and "继续沟通" in normalized_dialog
        and "温馨提示" in normalized_dialog
    )
    legacy_confirmation = "已沟通过" in dialog_text and "继续沟通" in dialog_text
    if not (new_job_confirmation or legacy_confirmation):
        raise _error(actions, "confirmation_unrecognized", operation_id, page, effect=True)
    confirm = _button_targets(
        dialog, {"继续沟通", "确认", "继续", "沟通新职位"}
    )
    if len(confirm) != 1:
        raise _error(actions, "confirmation_target_ambiguous", operation_id, page, effect=True)
    _tap_node(actions, confirm[0][1], page, deadline, operation_id)
    page, xml = navigation._read_after_effect(
        actions, deadline=deadline, operation_id=operation_id, previous_page=page,
    )
    return page, xml, "new_job_contact" if new_job_confirmation else mode


def start_conversation(
    actions: BossActions,
    ref: object,
    *,
    deadline: float,
    operation_id: str,
) -> ConversationStartResult:
    """读取职位详情字段后进入新沟通或已有会话，不再与聊天展示字段比对。"""

    from .. import jobs
    from ..jobs import JobRef

    if not isinstance(ref, JobRef):
        raise ValueError("ref must be a JobRef")

    def skipped_mismatch_result(detail_page: PageState, detail_root: ET.Element) -> ConversationStartResult:
        """构造已关闭建议层后的稳定跳过结果，不登记会话也不进入发送。"""

        fields = jobs._detail_values(detail_root)
        return ConversationStartResult(
            ConversationRef(
                contact=fields.get("recruiter") or ref.recruiter,
                company=fields.get("company") or ref.company,
                job=fields.get("title") or ref.title,
            ),
            "job_match_suggestion", (), detail_page,
            status="skipped",
            reason="job_match_suggestion",
            evidence={
                "dialog": "job_match_suggestion",
                "closed": True,
                "returned_to_detail": True,
                "close_clicks": 1,
            },
        )

    suggestion_page_kinds = frozenset({PageKind.JOB_DETAIL, PageKind.DIALOG})

    def observe_after_effect(
        observed_page: PageState, observed_xml: str | None,
    ) -> ConversationStartResult | None:
        """点击后若在职位详情/覆盖弹层场景出现建议层，仅关闭唯一 ``iv_close``。

        成功进入真实聊天页（或其它非职位详情/非弹层页面）时不再做建议层
        识别：聊天消息卡片/关闭控件等通用组件不得被误判为不匹配建议层，
        应继续既有成功路径。
        """

        if (
            observed_page.package != actions.boss_package
            or observed_page.kind not in suggestion_page_kinds
        ):
            return None
        if not isinstance(observed_xml, str) or not observed_xml:
            return None
        try:
            observed_root = ET.fromstring(observed_xml)
        except ET.ParseError:
            return None
        suggestion = navigation.job_match_suggestion_dialog(observed_root)
        if suggestion.status == "absent":
            return None
        detail_page, detail_root = jobs._dismiss_job_match_suggestion(
            actions, observed_page, observed_root, deadline=deadline,
            operation_id=operation_id, effect_before=True,
        )
        return skipped_mismatch_result(detail_page, detail_root)

    page, xml = _read_page(actions, deadline, operation_id)
    if xml is None:
        raise _error(actions, "unsupported_page", operation_id, page)
    try:
        page_root = ET.fromstring(xml)
    except ET.ParseError as error:
        raise _error(actions, "invalid_page", operation_id, page) from error
    initial_suggestion = (
        navigation.job_match_suggestion_dialog(page_root)
        if page.package == actions.boss_package and page.kind in suggestion_page_kinds
        else None
    )
    if initial_suggestion is not None and initial_suggestion.status != "absent":
        detail_page, detail_root = jobs._dismiss_job_match_suggestion(
            actions, page, page_root, deadline=deadline,
            operation_id=operation_id, effect_before=False,
        )
        return skipped_mismatch_result(detail_page, detail_root)
    if page.kind != PageKind.JOB_DETAIL:
        raise _error(actions, "unsupported_page", operation_id, page)
    page, detail_root, detail_fields = jobs._restore_detail_fields(
        actions, page, page_root, deadline=deadline, operation_id=operation_id,
    )

    buttons = _button_targets(detail_root, {"立即沟通", "继续沟通"})
    if len(buttons) != 1:
        raise _error(actions, "communication_action_unavailable", operation_id, page)
    button_text, button_bounds = buttons[0]
    mode = "new_contact" if button_text == "立即沟通" else "existing_conversation"
    _tap_node(actions, button_bounds, page, deadline, operation_id)
    chat_page, chat_xml = navigation._read_after_effect(
        actions, deadline=deadline, operation_id=operation_id, previous_page=page,
    )
    skipped = observe_after_effect(chat_page, chat_xml)
    if skipped is not None:
        return skipped
    chat_page, chat_xml, mode = _confirm_conversation_dialog(
        actions, chat_page, chat_xml, mode,
        deadline=deadline, operation_id=operation_id,
    )
    skipped = observe_after_effect(chat_page, chat_xml)
    if skipped is not None:
        return skipped
    if chat_page.kind == PageKind.CHAT and mode == "existing_conversation":
        # 客户端可能先显示旧会话、再异步弹出“是否继续沟通”确认框；有界复查一次。
        settle = min(_CONVERSATION_DIALOG_SETTLE_S, max(0.0, deadline - time.monotonic()))
        if settle > 0:
            time.sleep(settle)
        late_page, late_xml = _read_page(actions, deadline, operation_id)
        skipped = observe_after_effect(late_page, late_xml)
        if skipped is not None:
            return skipped
        chat_page, chat_xml, mode = _confirm_conversation_dialog(
            actions, late_page, late_xml, mode,
            deadline=deadline, operation_id=operation_id,
        )
    if chat_page.kind != PageKind.CHAT or chat_xml is None:
        raise _error(actions, "contact_not_confirmed", operation_id, chat_page, effect=True)

    company = detail_fields.get("company") or ref.company
    job = detail_fields.get("title") or ref.title
    # 列表卡片可能缺少招聘者字段；以详情实读招聘者作为联系人基准。
    detail_recruiter = detail_fields.get("recruiter") or ref.recruiter
    # 不再将聊天页展示字段与详情字段比对：沟通按钮来自当前详情页，客户端据此
    # 打开会话；聊天头与详情的公司/联系人展示并不等价。仅要求职位与公司可由
    # 详情或列表解析得到，缺失时仍按既有错误码保留现场。
    if not job:
        raise _error(actions, "job_identity_unavailable", operation_id, chat_page, effect=True)
    if not company:
        raise _error(actions, "company_identity_unavailable", operation_id, chat_page, effect=True)
    chat_root = ET.fromstring(chat_xml)

    header_nodes = tuple(
        node for node in chat_root.iter()
        if any(marker in node.attrib.get("resource-id", "").casefold()
               for marker in ("chat_header", "conversation_header", "conversation_title"))
    )
    contact = next((
        value for header in header_nodes
        if (value := _header_text(header, ("chat_header_contact", "contact_name", "boss_name", "tv_title")))
    ), None)
    resolved_contact = contact or detail_recruiter
    if not resolved_contact:
        # 聊天页与已核验详情都没有联系人；沟通点击已发生，不得返回无联系人“成功”对象。
        raise _error(actions, "identity_unavailable", operation_id, chat_page, effect=True)
    chat_company = next((
        _company_from_subtitle(value) for header in header_nodes
        if (value := _header_text(header, ("chat_header_company", "company_name", "tv_sub_title")))
    ), None)
    conversation_ref = ConversationRef(
        contact=resolved_contact,
        company=chat_company or company,
        job=job,
    )
    view = _view_from_xml(chat_page, chat_xml, conversation_ref)
    return ConversationStartResult(conversation_ref, mode, view.messages, chat_page)


def _edit_fields(root: ET.Element) -> list[ET.Element]:
    """返回当前页面可见的文本编辑控件，保留歧义供调用方拒绝。"""

    return [
        node for node in root.iter()
        if node.attrib.get("visible-to-user", "true").casefold() != "false"
        and ("edittext" in node.attrib.get("class", "").casefold()
             or "edit_text" in node.attrib.get("resource-id", "").casefold())
    ]


def _send_resource_bounds(root: ET.Element) -> tuple[int, int, int, int] | None:
    """从已知发送控件资源 ID 定位唯一可点击按钮。"""

    expected = {"btn_send", "iv_send", "tv_send", "send_button"}
    candidates = {
        bounds for node in root.iter()
        if node.attrib.get("visible-to-user", "true").casefold() != "false"
        and node.attrib.get("clickable", "").casefold() == "true"
        and node.attrib.get("resource-id", "").rsplit("/", 1)[-1].casefold() in expected
        if (bounds := _parse_bounds(node.attrib.get("bounds"))) is not None
    }
    if len(candidates) == 1:
        return next(iter(candidates))
    if candidates:
        return None
    # BOSS replaces the plus icon with an unlabelled paper-plane ImageView
    # when text exists. Require its calibrated input-row structure, not an
    # arbitrary right-side icon elsewhere in the page.
    fields = _edit_fields(root)
    if len(fields) != 1 or not _input_value(fields[0]):
        return None
    parents = {child: parent for parent in root.iter() for child in parent}
    row = parents.get(fields[0])
    container = parents.get(row) if row is not None else None
    if container is None or not container.attrib.get('resource-id', '').endswith('/chat_functions'):
        return None
    emotion = next((child for child in row.iter() if child.attrib.get('resource-id','').endswith('/mEmotionView')), None)
    emotion_bounds = _parse_bounds(emotion.attrib.get('bounds')) if emotion is not None else None
    if emotion_bounds is None:
        return None
    targets = [bounds for child in row
               if child.attrib.get('class') == 'android.widget.ImageView'
               and child.attrib.get('clickable') == 'true' and not child.attrib.get('resource-id')
               if (bounds := _parse_bounds(child.attrib.get('bounds'))) is not None
               and bounds[0] >= emotion_bounds[2]
               and bounds[1] < emotion_bounds[3] and bounds[3] > emotion_bounds[1]]
    return targets[0] if len(targets) == 1 else None


def _input_value(field: ET.Element) -> str | None:
    """用显式hint或已校准BOSS完整提示识别空输入；提示特征歧义不覆盖。

    “回复消息”“和Ta聊一聊~”是未读会话输入框的完整占位原文，按精确相等识别为空；
    包含该字样但另外还有内容的真实草稿仍返回原文，由草稿保护拒绝。
    """
    text = field.attrib.get("text", "")
    if not text:
        return ""
    if field.attrib.get("showing-hint-text", "").casefold() == "true":
        return ""
    hint = field.attrib.get("hint") or field.attrib.get("hint-text")
    if hint and text == hint:
        return ""
    if field.attrib.get("resource-id", "").endswith("/editText_with_scrollbar"):
        if text.strip() in {"回复消息", "和Ta聊一聊~", "和Ta聊一聊～", "介绍自己回复率更高哦~", "介绍自己回复率更高哦～", "请输入", "请输入消息", "请输入内容"}:
            return ""
        if any(token in text for token in ("介绍自己", "回复率更高", "请输入")):
            return None
    return text


def _message_signature(message: Message) -> tuple[str | None, str | None, str, str, str | None]:
    """返回有序消息比较字段，保留同文重复行而不以时间作为发送前置。"""

    return (
        message.message_id, message.timestamp_text, message.direction.value,
        message.type.value, message.content,
    )


def _added_message_indexes(
    before: tuple[Message, ...], after: tuple[Message, ...]
) -> tuple[set[int], int]:
    """用有序最长公共子序列标记新增行及发送前序列尾部锚点。"""

    left = tuple(_message_signature(message) for message in before)
    right = tuple(_message_signature(message) for message in after)
    lengths = [[0] * (len(right) + 1) for _ in range(len(left) + 1)]
    for i in range(len(left) - 1, -1, -1):
        for j in range(len(right) - 1, -1, -1):
            lengths[i][j] = (
                1 + lengths[i + 1][j + 1] if left[i] == right[j]
                else max(lengths[i + 1][j], lengths[i][j + 1])
            )
    matched_after: set[int] = set()
    baseline_tail = -1
    i = j = 0
    while i < len(left) and j < len(right):
        if left[i] == right[j]:
            matched_after.add(j)
            if i == len(left) - 1:
                baseline_tail = j
            i += 1
            j += 1
        elif lengths[i + 1][j] >= lengths[i][j + 1]:
            i += 1
        else:
            j += 1
    return set(range(len(after))) - matched_after, baseline_tail


def _target_delivery_state(root: ET.Element, text: str, new_indexes: set[int]) -> str:
    """读取本轮新增目标我方消息气泡上的发送失败或进行中状态。"""

    failed_tokens = ("发送失败", "发送未成功", "消息发送失败", "failed", "retry")
    pending_tokens = ("发送中", "正在发送", "sending", "pending", "uploading")
    for index, node in enumerate(_message_nodes(root)):
        if index not in new_indexes:
            continue
        labels = _all_labels(node)
        if not (text in labels or "\n".join(labels) == text):
            continue
        if _message_direction(node) != MessageDirection.OUTBOUND:
            continue
        state = " ".join(
            value for child in node.iter()
            for name in ("status", "state", "content-desc", "resource-id", "class")
            if (value := child.attrib.get(name, "").strip())
        ) + " " + " ".join(labels)
        normalized = "".join(state.casefold().split())
        if any("".join(token.casefold().split()) in normalized for token in failed_tokens):
            return "failed"
        if any("".join(token.casefold().split()) in normalized for token in pending_tokens):
            return "pending"
    return "clear"


def _validated_draft_hashes(values: Any) -> frozenset[str]:
    """校验调用方提供的已核实自动草稿 SHA-256 集合。"""

    if not isinstance(values, (tuple, list, set, frozenset)):
        raise ValueError("replace_verified_draft_sha256 must be a collection of sha256 strings")
    result = frozenset(values)
    if any(
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
        for value in result
    ):
        raise ValueError("replace_verified_draft_sha256 must contain lowercase sha256 strings")
    return result


def _validated_optional_draft_hash(value: Any) -> str | None:
    """校验可选的“用户确认替换的精确草稿哈希”为小写 64 位 SHA-256。"""

    if value is None:
        return None
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError("required_replace_draft_sha256 must be a lowercase sha256 string")
    return value


def _matches_known_draft(field: ET.Element, allowed: frozenset[str]) -> bool:
    """判断输入框非空草稿是否精确等同调用方已核实的自动输入草稿哈希。"""

    if not allowed:
        return False
    raw = field.attrib.get("text", "")
    candidates = tuple(dict.fromkeys(candidate for candidate in (raw, raw.strip()) if candidate))
    return any(
        sha256(candidate.encode("utf-8")).hexdigest() in allowed for candidate in candidates
    )


def chat_input_draft_sha256(xml: str | None) -> str | None:
    """只读提取唯一聊天输入框中非空草稿的 SHA-256，不返回或记录正文。

    占位提示、空输入、XML 不可解析或输入框不唯一均返回 None。
    """

    if not isinstance(xml, str) or not xml:
        return None
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return None
    fields = _edit_fields(root)
    if len(fields) != 1:
        return None
    raw = fields[0].attrib.get("text", "")
    if not raw or _input_value(fields[0]) in {None, ""}:
        return None
    return sha256(raw.encode("utf-8")).hexdigest()


def chat_input_is_empty(xml: str | None) -> bool:
    """判断唯一聊天输入框是否明确为空或完整占位，拒绝损坏、歧义或非空草稿。"""

    if not isinstance(xml, str) or not xml:
        return False
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return False
    fields = _edit_fields(root)
    return len(fields) == 1 and _input_value(fields[0]) == ""


def send_text(
    actions: BossActions,
    ref: ConversationRef,
    text: str,
    *,
    keyboard_package: str,
    resume_verified_draft: bool = False,
    before_send: Callable[[], bool] | None = None,
    on_input_verified: Callable[[], bool] | None = None,
    verify_identity: bool = True,
    replace_verified_draft_sha256: tuple[str, ...] = (),
    required_replace_draft_sha256: str | None = None,
    deadline: float,
    operation_id: str,
) -> SendTextResult:
    """核对目标和输入全文后单击一次发送，并独立报告输入法恢复。

    ``before_send`` 仅在 XML 全文核验歧义时调用，保留零参兼容；明确通过时跳过。
    ``on_input_verified`` 在全文核验或视觉兜底通过后、点击前无条件执行，供调用方
    记录预留或执行最后只读核对。
    任一回调返回 False 时
    不记录发送基线、不点击发送，并以 ``input_review_rejected`` 返回
    not_performed；调用方据此把输入与发送的审核预留分开。

    ``verify_identity=False`` 供未读回复使用：职位只是列表展示元数据，不参与
    聊天身份核对；同一会话由调用方以发送前上下文一致（目标消息键与有序消息
    序列未变化）保证，因此跳过 ``_verify_chat_identity``，
    只保留页面、输入框、草稿、全文与新增出站等机械核验。

    ``replace_verified_draft_sha256`` 只允许替换调用方已通过业务库证据确认属于
    本系统先前自动输入且明确未发送的草稿；哈希匹配时才清空重输（若草稿正文
    与本次 ``text`` 完全相同则按 ``resume_verified_draft`` 直接发送）；其它已有
    草稿仍按 ``draft_present`` 拒绝且不触碰。
    ``required_replace_draft_sha256`` 供用户显式确认清空当前观察到的草稿时使用：
    发送前两次读屏（准备输入法前与输入前刷新）都要求输入框仍存在且哈希精确
    等于该确认值；草稿期间改变、消失或变成其它草稿均以 ``draft_present``
    拒绝，零输入零点击、不误清空。
    """

    if not isinstance(ref, ConversationRef):
        raise ValueError("ref must be a ConversationRef")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text must be a non-empty string")
    allowed_drafts = _validated_draft_hashes(replace_verified_draft_sha256)
    required_draft = _validated_optional_draft_hash(required_replace_draft_sha256)
    if required_draft is not None:
        allowed_drafts = allowed_drafts | {required_draft}
    page, xml = _read_page(actions, deadline, operation_id)
    if page.kind != PageKind.CHAT or xml is None:
        raise _error(actions, "unsupported_page", operation_id, page)
    if verify_identity:
        _verify_chat_identity(actions, xml, ref, page, operation_id)
    root = ET.fromstring(xml)
    fields = _edit_fields(root)
    if len(fields) != 1:
        raise _error(actions, "message_input_unavailable", operation_id, page)
    if _input_value(fields[0]) is None:
        return SendTextResult("unknown", "input_placeholder_ambiguous", 0, "not_started", "not_needed", page)
    if required_draft is not None and (
        not _input_value(fields[0])
        or not _matches_known_draft(fields[0], frozenset({required_draft}))
    ):
        raise _error(actions, "draft_present", operation_id, page)
    resume_existing = resume_verified_draft and fields[0].attrib.get('text', '') == text
    replace_existing = False
    if _input_value(fields[0]) and not resume_existing:
        if _matches_known_draft(fields[0], allowed_drafts):
            if fields[0].attrib.get('text', '') == text:
                resume_existing = True
            else:
                replace_existing = True
        else:
            raise _error(actions, "draft_present", operation_id, page)
    if _parse_bounds(fields[0].attrib.get("bounds")) is None:
        raise _error(actions, "message_input_unavailable", operation_id, page)

    session = None
    prepare_status = "failed"
    restore_status = "not_needed"
    send_status = "not_performed"
    reason: str | None = None
    new_outbound_count = 0
    result_page: PageState | None = page
    result_xml: str | None = None
    send_dispatched = False
    delivery_state = "clear"
    restore_reserve_s = 5.0
    send_deadline = deadline - restore_reserve_s
    if send_deadline <= time.monotonic():
        return SendTextResult(
            "not_performed", "send_restore_budget_unavailable", 0,
            "not_started", "not_needed", page,
        )
    try:
        try:
            session = actions.device.prepare_text_input(
                keyboard_package,
                timeout_s=_remaining(actions, send_deadline, operation_id, page),
                parent_operation_id=operation_id,
            )
            prepare_status = "prepared"
        except DeviceError as error:
            prepare_status = "unknown" if error.effect_may_have_occurred else "failed"
            restore_status = getattr(error, "input_method_restore_status", "not_available")
            send_status = "unknown" if error.effect_may_have_occurred else "not_performed"
            reason = "input_method_prepare_failed"
        if session is not None:
            try:
                refreshed_page, refreshed_xml = _read_page(actions, send_deadline, operation_id)
                if refreshed_page.kind != PageKind.CHAT or refreshed_xml is None:
                    raise _error(actions, "chat_changed", operation_id, refreshed_page)
                if verify_identity:
                    _verify_chat_identity(actions, refreshed_xml, ref, refreshed_page, operation_id)
                refreshed_root = ET.fromstring(refreshed_xml)
                refreshed_fields = _edit_fields(refreshed_root)
                if len(refreshed_fields) != 1:
                    raise _error(actions, "message_input_unavailable", operation_id, refreshed_page)
                refreshed_value = _input_value(refreshed_fields[0])
                if refreshed_value is None:
                    send_status = "unknown"
                    raise _error(actions, "input_placeholder_ambiguous", operation_id, refreshed_page)
                refreshed_text = refreshed_fields[0].attrib.get("text", "")
                if required_draft is not None and (
                    not refreshed_value
                    or not _matches_known_draft(refreshed_fields[0], frozenset({required_draft}))
                ):
                    # 用户确认清空的草稿必须仍精确存在；期间变化或消失时拒绝替换/输入。
                    raise _error(actions, "draft_present", operation_id, refreshed_page)
                if refreshed_value:
                    if (resume_verified_draft and refreshed_text == text) or (
                        refreshed_text == text
                        and _matches_known_draft(refreshed_fields[0], allowed_drafts)
                    ):
                        resume_existing = True
                        replace_existing = False
                    elif _matches_known_draft(refreshed_fields[0], allowed_drafts):
                        resume_existing = False
                        replace_existing = True
                    else:
                        raise _error(actions, "draft_present", operation_id, refreshed_page)
                else:
                    resume_existing = False
                    replace_existing = False
                field_bounds = _parse_bounds(refreshed_fields[0].attrib.get("bounds"))
                if field_bounds is None:
                    raise _error(actions, "message_input_unavailable", operation_id, refreshed_page)
                if not resume_existing:
                    _tap_node(actions, field_bounds, refreshed_page, send_deadline, operation_id)
                    time.sleep(min(0.8, _remaining(actions, send_deadline, operation_id, refreshed_page)))
                    actions.device.input_text(
                        text, method="adb_keyboard", keyboard_package=keyboard_package,
                        replace_existing=replace_existing,
                        timeout_s=_remaining(actions, send_deadline, operation_id, refreshed_page),
                        parent_operation_id=operation_id,
                    )
                input_page, input_xml = _read_page(actions, send_deadline, operation_id)
                if input_page.kind != PageKind.CHAT or input_xml is None:
                    raise _error(actions, "input_verification_unavailable", operation_id, input_page, effect=True)
                if verify_identity:
                    _verify_chat_identity(actions, input_xml, ref, input_page, operation_id)
                input_root = ET.fromstring(input_xml)
                input_fields = _edit_fields(input_root)
                if (len(input_fields) == 1 and input_fields[0].attrib.get("text", "") != text
                        and _input_value(input_fields[0]) == ""):
                    # The first broadcast may precede an editor connection. Only
                    # retry our input into an observed empty/placeholder field;
                    # never clear an unexpected draft and never retry a send.
                    retry_bounds = _parse_bounds(input_fields[0].attrib.get("bounds"))
                    if retry_bounds is not None:
                        _tap_node(actions, retry_bounds, input_page, send_deadline, operation_id)
                        time.sleep(min(0.4, _remaining(actions, send_deadline, operation_id, input_page)))
                        actions.device.input_text(
                            text, method="adb_keyboard", keyboard_package=keyboard_package,
                            replace_existing=True,
                            timeout_s=_remaining(actions, send_deadline, operation_id, input_page),
                            parent_operation_id=operation_id,
                        )
                        input_page, input_xml = _read_page(actions, send_deadline, operation_id)
                        if input_page.kind != PageKind.CHAT or input_xml is None:
                            raise _error(actions, "input_verification_unavailable", operation_id, input_page, effect=True)
                        if verify_identity:
                            _verify_chat_identity(actions, input_xml, ref, input_page, operation_id)
                        input_root = ET.fromstring(input_xml)
                        input_fields = _edit_fields(input_root)
                if len(input_fields) != 1 or input_fields[0].attrib.get("text", "") != text:
                    if before_send is None:
                        raise _error(actions, "input_text_unconfirmed", operation_id, input_page, effect=True)
                    if not before_send():
                        raise _error(actions, "input_review_rejected", operation_id, input_page)
                send_targets = _button_targets(input_root, {"发送"})
                send_bounds = send_targets[0][1] if len(send_targets) == 1 else _send_resource_bounds(input_root)
                if send_bounds is None:
                    raise _error(actions, "send_control_unavailable", operation_id, input_page)
                if on_input_verified is not None and not on_input_verified():
                    raise _error(actions, "input_review_rejected", operation_id, input_page)

                # Capture the baseline only after the exact input is visible: IME
                # changes can otherwise expose older matching messages.
                before_view = _view_from_xml(input_page, input_xml, ref)
                _tap_node(actions, send_bounds, input_page, send_deadline, operation_id)
                send_dispatched = True
                while True:
                    result_page, result_xml = _read_page(actions, send_deadline, operation_id)
                    if result_page.kind != PageKind.CHAT or result_xml is None:
                        raise _error(actions, "send_result_unknown", operation_id, result_page, effect=True)
                    if verify_identity:
                        _verify_chat_identity(actions, result_xml, ref, result_page, operation_id)
                    result_root = ET.fromstring(result_xml)
                    after_view = _view_from_xml(result_page, result_xml, ref)
                    added_indexes, baseline_tail = _added_message_indexes(
                        before_view.messages, after_view.messages,
                    )
                    additions = [
                        (index, message) for index, message in enumerate(after_view.messages)
                        if index in added_indexes
                        and message.direction == MessageDirection.OUTBOUND
                        and message.type == MessageType.TEXT
                        and (message.content or "") == text
                    ]
                    delivery_state = _target_delivery_state(result_root, text, added_indexes)
                    if delivery_state == "failed":
                        send_status = "failed"
                        reason = "send_failed"
                        break
                    if delivery_state == "pending":
                        remaining = send_deadline - time.monotonic()
                        if remaining <= 0:
                            send_status = "unknown"
                            reason = "send_pending_unconfirmed"
                            break
                        time.sleep(min(0.1, remaining))
                        continue
                    if len(additions) == 1:
                        index, message = additions[0]
                        # IDs strengthen identity when exposed, but normal BOSS
                        # text bubbles may have neither IDs nor fresh time labels.
                        before_messages = before_view.messages
                        prefix_preserved = tuple(
                            _message_signature(old) for old in before_messages
                        ) == tuple(
                            _message_signature(old) for old in after_view.messages[:index]
                        )
                        has_other_anchor = any(
                            old.direction != MessageDirection.OUTBOUND
                            or (old.content or "") != text
                            for old in before_messages
                        )
                        result_fields = _edit_fields(result_root)
                        input_consumed = (
                            len(result_fields) == 1
                            and _input_value(result_fields[0]) == ""
                        )
                        same_id_seen = message.message_id is not None and any(
                            old.message_id == message.message_id for old in before_messages
                        )
                        fresh_id = message.message_id is not None and not same_id_seen
                        retained_tail = (
                            index > 0 and before_view.latest_tail_visible is True
                            and tuple(_message_signature(old) for old in before_messages[-index:])
                            == tuple(_message_signature(old) for old in after_view.messages[:index])
                        )
                        sequence_evidence = retained_tail or prefix_preserved and (
                            not before_messages or has_other_anchor
                            or before_view.latest_tail_visible is True
                        )
                        # 用户确认口径的兜底：唯一新增出站整段正文与本次文本完全
                        # 一致、位于最新尾部、输入框已恢复空/占位且无失败/发送中
                        # 状态时，即使同屏还多出一行非出站（如回执/系统提示）或缺少
                        # 稳定 ID、前缀锚点，也确认本轮发送成功。
                        exact_tail_outbound = (
                            not same_id_seen
                            and (message.content or "") == text
                            and index == len(after_view.messages) - 1
                            and input_consumed
                            and delivery_state == "clear"
                            and after_view.latest_tail_visible is not False
                        )
                        if (
                            not same_id_seen
                            and (fresh_id or sequence_evidence)
                            and (not before_messages or baseline_tail >= 0)
                            and index > baseline_tail
                            and index == len(after_view.messages) - 1
                            and added_indexes == {index}
                            and input_consumed
                            and before_view.latest_tail_visible is not False
                            and after_view.latest_tail_visible is not False
                        ) or exact_tail_outbound:
                            send_status = "performed"
                            new_outbound_count = 1
                        else:
                            send_status = "unknown"
                            reason = "new_outbound_identity_unconfirmed"
                        break
                    if len(additions) > 1:
                        send_status = "unknown"
                        reason = "new_outbound_message_ambiguous"
                        break
                    remaining = send_deadline - time.monotonic()
                    if remaining <= 0:
                        send_status = "unknown"
                        reason = "new_outbound_message_unconfirmed"
                        break
                    time.sleep(min(0.1, remaining))
            except BossActionError as error:
                result_page = error.page or result_page
                result_xml = None
                send_status = "unknown" if send_dispatched or error.effect_may_have_occurred or error.reason == "input_placeholder_ambiguous" else "not_performed"
                reason = (
                    "send_pending_unconfirmed"
                    if send_dispatched and delivery_state == "pending" and error.reason == "timeout"
                    else error.reason
                )
            except DeviceError as error:
                result_xml = None
                send_status = "unknown" if send_dispatched or error.effect_may_have_occurred else "not_performed"
                reason = error.reason
    finally:
        if session is not None:
            try:
                restore_remaining = deadline - time.monotonic()
                if restore_remaining <= 0:
                    restore_status = "not_attempted_deadline"
                else:
                    actions.device.restore_text_input(
                        session,
                        timeout_s=min(restore_reserve_s, restore_remaining),
                        parent_operation_id=operation_id,
                    )
                    restore_status = "restored"
            except DeviceError:
                restore_status = "failed"

    return SendTextResult(
        send_status, reason, new_outbound_count,
        prepare_status, restore_status, result_page,
        ui_xml=result_xml,
    )
