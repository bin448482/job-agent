"""在当前 BOSS 聊天顶部工具栏单次进入一个入口，并按明确授权确认或取消。

顶部入口只接受精确可见标签；本模块不猜测坐标、不重放未知副作用。
``confirm_chat_shortcut`` 只在当前页面为真实弹窗、弹窗内存在唯一确定语义
控件时点击一次，用于发简历/换微信/换电话的确认分支；取消入口只接受明确
关闭语义，不点击确认/交换/发送等业务按钮。
"""

from __future__ import annotations

import hashlib
import struct
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import TYPE_CHECKING

from actions.device.interface import DeviceError

from . import messages, navigation, recovery
from ._xml import _visible
from .types import BossActionError, ChatShortcutResult, PageKind, PageState, RecoveryEvidence

if TYPE_CHECKING:
    from .actions import BossActions


# 顶部入口只接受精确可见标签；不做包含、模糊或坐标猜测。
SHORTCUT_LABELS = {"resume": "发简历", "wechat": "换微信", "phone": "换电话"}
_TOP_ENTRY_STATES = {
    "resume": {"发简历": "executable", "已发送": "done", "已发简历": "done", "请求中": "requested"},
    "wechat": {"换微信": "executable", "请求中": "requested", "已交换": "done", "已换微信": "done", "查看微信": "done"},
    "phone": {"换电话": "executable", "请求中": "requested", "已交换": "done", "已换电话": "done", "查看电话": "done"},
}
# 取消预览只接受明确关闭语义，不点击确认/交换/发送等业务按钮。
CANCEL_LABELS = ("取消", "关闭", "暂不", "以后再说", "不了")
# 交换确认只接受程序绑定的确定语义；发送/提交等未绑定语义一律拒绝。
CONFIRM_LABELS = ("确定", "确认", "确认交换")
_LABEL_RESOURCE_SUFFIX = "mtextview"
# BOSS 聊天页顶部工具栏从左到右依次是电话、微信、简历；分类按该视觉顺序配对。
_TOOLBAR_ORDER = ("phone", "wechat", "resume")
# 消息流容器：其中的同名标签属于聊天内容卡片，不属于顶部工具栏。
_MESSAGE_FLOW_SUFFIXES = frozenset(
    {"mrecycleview", "recyclerview", "ll_card_view", "ll_more_button_view", "ll_two_button_view"}
)


def _inside_message_flow(
    node: ET.Element, parents: dict[ET.Element, ET.Element]
) -> bool:
    """判断节点是否位于聊天消息列表或内嵌卡片子树内。"""

    ancestor = parents.get(node)
    while ancestor is not None:
        if navigation._resource_suffix(ancestor) in _MESSAGE_FLOW_SUFFIXES:
            return True
        ancestor = parents.get(ancestor)
    return False


# 聊天消息流内嵌附件简历请求卡：标题与右侧同意按钮都来自真机观察值。
_INLINE_CARD_SUFFIXES = frozenset(
    {"ll_card_view", "ll_more_button_view", "ll_two_button_view"}
)
_INLINE_ATTACHMENT_REQUEST_TITLE = "我想要一份您的附件简历，您是否同意"
_INLINE_ATTACHMENT_CONSENT_LABEL = "同意"


@dataclass(frozen=True)
class InlineAttachmentConsent:
    """描述聊天消息流内嵌附件简历请求卡的只读识别结果。

    ``status`` 为 ``absent``（无该请求卡，可回退原顶部入口）、``ready``（唯一
    卡片标题且唯一可点击 ``同意`` 按钮边界）、``ambiguous``（标题或同意按钮
    不唯一）或 ``unavailable``（标题存在但卡片/按钮结构不可安全点击）。
    """

    status: str
    consent_bounds: tuple[int, int, int, int] | None = None
    reason: str | None = None


def _is_inline_attachment_title(text: str) -> bool:
    """判断节点文本是否为已知附件简历请求标题（容忍末尾问号）。"""

    return text.strip().rstrip("？?").strip() == _INLINE_ATTACHMENT_REQUEST_TITLE


def inline_attachment_consent_target(ui_xml: str) -> InlineAttachmentConsent:
    """只读定位消息流内唯一附件请求卡的唯一可点击「同意」按钮。

    仅接受消息流卡片子树内精确标题 ``我想要一份您的附件简历，您是否同意`` 与
    同一卡片内唯一可见 ``tv_dialog_btn_right`` 精确标签 ``同意``。标题缺失
    返回 ``absent``；重复标题/按钮返回 ``ambiguous``；标题存在但卡片结构、
    按钮可点击性或 bounds 不成立返回 ``unavailable``，绝不返回「拒绝」按钮。
    """

    try:
        root = ET.fromstring(ui_xml)
    except (ET.ParseError, TypeError):
        return InlineAttachmentConsent("unavailable", reason="xml_invalid")
    parents = {child: parent for parent in root.iter() for child in parent}
    titles = [
        node for node in root.iter()
        if navigation._resource_suffix(node) == "tv_text"
        and _visible(node)
        and _is_inline_attachment_title(node.attrib.get("text") or "")
        and _inside_message_flow(node, parents)
    ]
    if not titles:
        return InlineAttachmentConsent("absent")
    if len(titles) != 1:
        return InlineAttachmentConsent("ambiguous", reason="title_not_unique")
    title = titles[0]
    card = None
    ancestor = parents.get(title)
    while ancestor is not None:
        if (
            navigation._resource_suffix(ancestor) in _INLINE_CARD_SUFFIXES
            and _inside_message_flow(ancestor, parents)
            and any(
                navigation._resource_suffix(node) in {
                    "tv_dialog_btn_left", "tv_dialog_btn_right",
                }
                for node in ancestor.iter()
            )
        ):
            card = ancestor
            break
        ancestor = parents.get(ancestor)
    if card is None:
        return InlineAttachmentConsent("ambiguous", reason="card_structure_missing")
    visible_matches = [
        node for node in card.iter()
        if _visible(node)
        and _label_matches(node, _INLINE_ATTACHMENT_CONSENT_LABEL)
    ]
    if not visible_matches:
        return InlineAttachmentConsent("unavailable", reason="consent_missing")
    if len(visible_matches) != 1:
        return InlineAttachmentConsent("ambiguous", reason="consent_not_unique")
    consent = visible_matches[0]
    if navigation._resource_suffix(consent) != "tv_dialog_btn_right":
        return InlineAttachmentConsent("unavailable", reason="consent_wrong_control")
    if consent.attrib.get("clickable", "").casefold() != "true":
        return InlineAttachmentConsent("unavailable", reason="consent_not_clickable")
    bounds = messages._parse_bounds(consent.attrib.get("bounds"))
    if bounds is None:
        return InlineAttachmentConsent("unavailable", reason="consent_bounds_invalid")
    return InlineAttachmentConsent("ready", consent_bounds=bounds)


def _label_matches(node: ET.Element, expected: str) -> bool:
    """只接受文本或 content-desc 精确等于目标标签的节点。"""

    return any(
        node.attrib.get(name, "").strip() == expected
        for name in ("text", "content-desc", "content_description")
    )


def classify_top_entry_labels(ui_xml: str) -> dict[str, str]:
    """仅按 XML 中唯一、精确的顶部入口标签分类三个动作状态。

    返回 ``executable``、``requested``、``done``；任一标签缺失、重复、未知或
    XML 无法解析时统一返回 ``unknown``，由工作流回退视觉审核。
    """

    try:
        root = ET.fromstring(ui_xml)
    except (ET.ParseError, TypeError):
        return {key: "unknown" for key in SHORTCUT_LABELS}
    parents = {child: parent for parent in root.iter() for child in parent}
    ordered: list[tuple[tuple[int, int, int, int] | None, str]] = []
    for node in root.iter():
        if navigation._resource_suffix(node) != _LABEL_RESOURCE_SUFFIX or _inside_message_flow(node, parents):
            continue
        if not _visible(node):
            continue
        text = (node.attrib.get("text") or node.attrib.get("content-desc") or "").strip()
        if text in SHORTCUT_LABELS.values() or text in {
            "请求中", "已交换", "已发送", "已发简历", "已换微信", "已换电话",
            "查看微信", "查看电话",
        }:
            ordered.append((messages._parse_bounds(node.attrib.get("bounds")), text))
    if len(ordered) != len(SHORTCUT_LABELS):
        return {key: "unknown" for key in SHORTCUT_LABELS}
    if all(bounds is not None for bounds, _ in ordered):
        ordered.sort(key=lambda item: (item[0][0], item[0][1]))
    statuses: dict[str, str] = {}
    for key, (_, text) in zip(_TOOLBAR_ORDER, ordered):
        if text == SHORTCUT_LABELS[key]:
            statuses[key] = "executable"
        elif text in _TOP_ENTRY_STATES[key]:
            statuses[key] = _TOP_ENTRY_STATES[key][text]
        else:
            return {name: "unknown" for name in SHORTCUT_LABELS}
    return statuses


def _toolbar_bounds(
    root: ET.Element, expected: str
) -> tuple[tuple[int, int, int, int] | None, str]:
    """用唯一标签定位同边界按钮，或交换栏内只含该标签的独立按钮。"""

    parents = {child: parent for parent in root.iter() for child in parent}
    matches: list[tuple[ET.Element, tuple[int, int, int, int]]] = []
    for node in root.iter():
        if navigation._resource_suffix(node) != _LABEL_RESOURCE_SUFFIX:
            continue
        if not _visible(node) or not _label_matches(node, expected):
            continue
        if _inside_message_flow(node, parents):
            continue
        bounds = messages._parse_bounds(node.attrib.get("bounds"))
        if bounds is None:
            continue
        matches.append((node, bounds))
    if not matches:
        return None, "shortcut_unavailable"
    if len(matches) > 1:
        return None, "shortcut_ambiguous"

    node, bounds = matches[0]
    current: ET.Element | None = node
    while current is not None:
        if current.attrib.get("clickable", "").casefold() == "true":
            if not _visible(current):
                return None, "shortcut_not_clickable"
            button = messages._parse_bounds(current.attrib.get("bounds"))
            if button == bounds:
                return bounds, "ok"
            toolbar = parents.get(current)
            while toolbar is not None and navigation._resource_suffix(toolbar) != "mtempexchangelayout":
                toolbar = parents.get(toolbar)
            labels = [child for child in current.iter()
                      if navigation._resource_suffix(child) == _LABEL_RESOURCE_SUFFIX and _visible(child)]
            if (toolbar is not None and labels == [node] and button
                    and button[0] <= bounds[0] < bounds[2] <= button[2]
                    and button[1] <= bounds[1] < bounds[3] <= button[3]):
                return button, "ok"
            return None, "shortcut_not_clickable"
        current = parents.get(current)
    return None, "shortcut_not_clickable"


def resume_already_sent(ui_xml: str) -> bool:
    """按聊天内系统提示判断附件简历已发送，弥补顶部标签仍显示「发简历」。

    只接受平台明确发送/查看附件的系统行；「附件简历请求已发送」等请求行不算。
    BOSS 真机发送成功后会出现「您的附件简历 <文件名> 已发送给Boss」，该行也
    视为已发送，避免据此误报 unknown。
    """

    try:
        root = ET.fromstring(ui_xml)
    except (ET.ParseError, TypeError):
        return False
    sent_labels = {
        "对方已同意，您的附件简历已发送给对方",
        "附件简历已发送",
        "对方已查看了您的附件简历",
    }
    for node in root.iter():
        text = (node.get("text") or "").strip()
        if not text:
            continue
        if text in sent_labels:
            return True
        if (
            text.startswith("您的附件简历")
            and "请求" not in text
            and ("已发送给Boss" in text or "已发送给对方" in text)
        ):
            return True
    return False


def _conversation_key(xml: str) -> str | None:
    """从聊天 XML 的明确字段派生不可逆会话键，用于关闭后核对原会话。"""

    root, _, _ = messages._tree(xml)
    contact = messages._header_text(
        root, ("chat_header_contact", "contact_name", "boss_name", "tv_title")
    )
    company = next(
        (
            messages._company_from_subtitle(value)
            for token in ("chat_header_company", "company_name", "tv_sub_title")
            if (value := messages._header_text(root, (token,)))
        ),
        None,
    )
    company = company or messages._header_text(root, ("tv_company_name",))
    job = messages._header_text(
        root, ("tv_position_name", "tv_job_name", "job_title", "tv_position", "position_name")
    )
    values = tuple(value for value in (contact, company, job) if value)
    if not values:
        return None
    return hashlib.sha256("|".join(values).encode("utf-8")).hexdigest()[:16]


def _capture(
    actions: BossActions,
    *,
    deadline: float,
    operation_id: str,
    page: PageState,
    ui_xml: str | None,
) -> RecoveryEvidence | None:
    """在 BOSS 页面内配对页面、原始 XML 和截图；外部页面不采集。"""

    if ui_xml is None:
        return None
    try:
        screenshot = actions.device.screenshot(
            timeout_s=navigation._remaining_timeout(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
    except DeviceError as error:
        raise navigation._action_error(
            actions, error.reason, operation_id, page, device_error=error
        ) from error
    return RecoveryEvidence(
        page=page, ui_xml=ui_xml, screenshot=screenshot, candidates=()
    )


def _after_capture(
    actions: BossActions,
    *,
    deadline: float,
    operation_id: str,
    page: PageState,
    ui_xml: str | None,
) -> RecoveryEvidence | None:
    """点击后允许页面离开 BOSS；只在 BOSS 页面内补截图。"""

    if ui_xml is None:
        return None
    try:
        return _capture(
            actions,
            deadline=deadline,
            operation_id=operation_id,
            page=page,
            ui_xml=ui_xml,
        )
    except BossActionError:
        # 点击已发生，截图失败不夸大业务结果；XML 与前台仍回报。
        return RecoveryEvidence(page=page, ui_xml=ui_xml, screenshot=b"", candidates=())


def _toolbar_label_bounds(root: ET.Element, expected: str) -> tuple[int, int, int, int] | None:
    """返回唯一可见顶部标签自身的 bounds，供点击优先落在文字上。"""

    parents = {child: parent for parent in root.iter() for child in parent}
    labels = [
        node for node in root.iter()
        if navigation._resource_suffix(node) == _LABEL_RESOURCE_SUFFIX
        and _visible(node)
        and _label_matches(node, expected)
        and not _inside_message_flow(node, parents)
    ]
    if len(labels) != 1:
        return None
    return messages._parse_bounds(labels[0].attrib.get("bounds"))


def _toolbar_icon_bounds(root: ET.Element, expected: str) -> tuple[int, int, int, int] | None:
    """返回唯一顶部入口 clickable 容器内图标的 bounds，供点击优先落在图标上。"""

    parents = {child: parent for parent in root.iter() for child in parent}
    labels = [
        node for node in root.iter()
        if navigation._resource_suffix(node) == _LABEL_RESOURCE_SUFFIX
        and _visible(node)
        and _label_matches(node, expected)
        and not _inside_message_flow(node, parents)
    ]
    if len(labels) != 1:
        return None
    current = parents.get(labels[0])
    container = None
    while current is not None:
        if current.attrib.get("clickable", "").casefold() == "true":
            container = current
            break
        current = parents.get(current)
    if container is None:
        return None
    icons = [
        node for node in container.iter()
        if navigation._resource_suffix(node) == "miconview" and _visible(node)
    ]
    if len(icons) != 1:
        return None
    return messages._parse_bounds(icons[0].attrib.get("bounds"))


def _contains(outer: tuple[int, int, int, int], inner: tuple[int, int, int, int]) -> bool:
    """判断 inner 的四边是否完全落在 outer 内。"""

    return (outer[0] <= inner[0] < inner[2] <= outer[2]
            and outer[1] <= inner[1] < inner[3] <= outer[3])


def _png_dimensions(data: bytes) -> tuple[int, int] | None:
    """读取 PNG 头中的像素宽高；格式不符时返回 None。"""

    if not isinstance(data, bytes) or not data.startswith(b"\x89PNG\r\n\x1a\n") or len(data) < 24:
        return None
    if data[12:16] != b"IHDR":
        return None
    width, height = struct.unpack_from(">II", data, 16)
    if width <= 0 or height <= 0:
        return None
    return width, height


def _reusable_evidence(
    actions: BossActions,
    before: RecoveryEvidence | None,
    *,
    expected_kind: PageKind,
    deadline: float,
    operation_id: str,
) -> tuple[PageState, str, RecoveryEvidence] | None:
    """核对前台包、Activity、页面分类与截屏尺寸后复用调用方刚取得的证据。

    仅接受 BOSS 包内、页面类别与期望一致、具有非空 XML 与合法 PNG 尺寸的
    配对证据；通过一次前台读取和一次尺寸读取复核当前仍处于同一页面，任一
    不满足或异常时返回 None，由调用方回退完整读取。
    """

    if not isinstance(before, RecoveryEvidence):
        return None
    evidence_page = before.page
    if (
        not isinstance(evidence_page, PageState)
        or evidence_page.kind != expected_kind
        or evidence_page.package != actions.boss_package
        or not isinstance(before.ui_xml, str)
        or not before.ui_xml.strip()
        or not isinstance(before.screenshot, bytes)
        or not before.screenshot
    ):
        return None
    dimensions = _png_dimensions(before.screenshot)
    if dimensions is None:
        return None
    if expected_kind == PageKind.CHAT and not (
        evidence_page.activity or ""
    ).endswith("ChatRoomActivity"):
        return None
    try:
        foreground = actions.device.get_foreground_app(
            timeout_s=navigation._remaining_timeout(
                actions, deadline, operation_id, evidence_page,
            ),
            parent_operation_id=operation_id,
        )
    except DeviceError:
        return None
    if (
        foreground.package != actions.boss_package
        or foreground.activity != evidence_page.activity
    ):
        return None
    try:
        size = actions.device.get_screen_size(
            timeout_s=navigation._remaining_timeout(
                actions, deadline, operation_id, evidence_page,
            ),
            parent_operation_id=operation_id,
        )
    except DeviceError:
        return None
    if (size.width, size.height) != dimensions:
        return None
    try:
        classified = navigation._classify_ui(
            foreground.package, foreground.activity, before.ui_xml,
            boss_package=actions.boss_package,
        )
    except ValueError:
        return None
    if classified.kind != expected_kind:
        return None
    return evidence_page, before.ui_xml, before


def _confirm_semantics_ready(action: str, ui_xml: str) -> bool:
    """重新核对弹窗内唯一确定语义按钮与动作绑定是否成立。"""

    try:
        root = ET.fromstring(ui_xml)
        candidates = [
            item for item in recovery.dialog_candidates(ui_xml)
            if item.label in CONFIRM_LABELS
        ]
        resume_dialog = any(
            navigation.is_resume_confirmation(dialog)
            for dialog in navigation.dialog_roots(root)
        )
    except (ET.ParseError, ValueError):
        return False
    if (action == "resume") != resume_dialog:
        return False
    return len(candidates) == 1 and not candidates[0].ambiguous


def tap_chat_shortcut(
    actions: BossActions,
    action: str,
    *,
    deadline: float,
    operation_id: str,
    before: RecoveryEvidence | None = None,
) -> ChatShortcutResult:
    """在当前聊天顶部工具栏精确点击一个入口一次，并回报最新页面。

    ``before`` 可选传入结构检查刚取得的同页证据：核对前台包、Activity、聊天页
    分类、截屏尺寸与唯一顶部标签后复用，任一不满足即回退完整读取；点击仍只发生
    一次，点击后证据与未知不重放语义不变。
    """

    if action not in SHORTCUT_LABELS:
        raise ValueError("action must be resume, wechat or phone")
    reused = _reusable_evidence(
        actions, before, expected_kind=PageKind.CHAT,
        deadline=deadline, operation_id=operation_id,
    )
    if reused is not None:
        try:
            root = ET.fromstring(reused[1])
            bounds, _ = _toolbar_bounds(root, SHORTCUT_LABELS[action])
        except (ET.ParseError, ValueError):
            bounds = None
        if bounds is None or _conversation_key(reused[1]) is None:
            reused = None
    if reused is not None:
        page, ui_xml, before_evidence = reused
    else:
        page, ui_xml = navigation._read_page(
            actions, deadline=deadline, operation_id=operation_id
        )
        before_evidence = _capture(
            actions, deadline=deadline, operation_id=operation_id, page=page, ui_xml=ui_xml
        )
    if page.kind != PageKind.CHAT or not (page.activity or "").endswith("ChatRoomActivity"):
        return ChatShortcutResult(
            action=action, status="not_chat_page", reason=None, clicks=0,
            page_before=page, page_after=None, before=before_evidence, after=None,
        )
    if ui_xml is None:
        return ChatShortcutResult(
            action=action, status="not_chat_page", reason=None, clicks=0,
            page_before=page, page_after=None, before=before_evidence, after=None,
        )
    bounds, reason = _toolbar_bounds(ET.fromstring(ui_xml), SHORTCUT_LABELS[action])
    if bounds is None:
        return ChatShortcutResult(
            action=action, status=reason, reason=None, clicks=0,
            page_before=page, page_after=None, before=before_evidence, after=None,
        )

    key = _conversation_key(ui_xml)
    root = ET.fromstring(ui_xml)
    icon_bounds = _toolbar_icon_bounds(root, SHORTCUT_LABELS[action])
    label_bounds = _toolbar_label_bounds(root, SHORTCUT_LABELS[action])
    if icon_bounds is not None and _contains(bounds, icon_bounds):
        tap_bounds = icon_bounds
    elif label_bounds is not None and _contains(bounds, label_bounds):
        tap_bounds = label_bounds
    else:
        tap_bounds = bounds
    messages._tap_node(actions, tap_bounds, page, deadline, operation_id)
    after_page, after_xml = navigation._read_after_effect(
        actions,
        deadline=deadline,
        operation_id=operation_id,
        previous_page=page,
        wait_s=3.0,
    )
    after = _after_capture(
        actions, deadline=deadline, operation_id=operation_id,
        page=after_page, ui_xml=after_xml,
    )
    if after_page.kind == PageKind.DIALOG:
        status = "preview_opened"
    elif after_page.kind == PageKind.CHAT:
        # 入口可能已直接发起请求但界面无新弹窗；保留单次点击，不重放。
        status = "click_unconfirmed"
    else:
        status = "page_changed"
    return ChatShortcutResult(
        action=action, status=status, reason=None, clicks=1,
        page_before=page, page_after=after_page, before=before_evidence, after=after,
        conversation_key=key,
    )


def tap_inline_attachment_consent(
    actions: BossActions,
    ref: messages.ConversationRef,
    *,
    deadline: float,
    operation_id: str,
    before: RecoveryEvidence | None = None,
) -> ChatShortcutResult:
    """在当前聊天消息流唯一附件请求卡点击一次「同意」按钮。

    点击前要求 BOSS 聊天页、目标身份匹配且请求卡与可点击同意按钮都唯一；标题
    缺失返回 ``inline_absent``（由工作流回退原顶部入口），标题存在但结构歧义或
    不可点击时零点并返回稳定状态。点击只发生一次，点击后读取页面与配对证据；
    ``before`` 仅在满足前台/页面/尺寸/身份/卡片就绪守卫后复用，任一失效回退
    完整读取，不把旧帧当作当前授权。
    """

    reused = _reusable_evidence(
        actions, before, expected_kind=PageKind.CHAT,
        deadline=deadline, operation_id=operation_id,
    )
    target: InlineAttachmentConsent | None = None
    if reused is not None:
        page, ui_xml, before_evidence = reused
        try:
            messages._verify_chat_identity(
                actions, ui_xml, ref, page, operation_id, require_all=True,
            )
            target = inline_attachment_consent_target(ui_xml)
        except (ET.ParseError, ValueError, BossActionError):
            reused = None
        else:
            if target.status == "absent" or _conversation_key(ui_xml) is None:
                reused = None
    if reused is None:
        page, ui_xml = navigation._read_page(
            actions, deadline=deadline, operation_id=operation_id
        )
        if ui_xml is None:
            return ChatShortcutResult(
                action="resume", status="not_chat_page", reason="invalid_page",
                clicks=0, page_before=page, page_after=None, before=None, after=None,
                surface="inline_attachment_request",
            )
        before_evidence = _capture(
            actions, deadline=deadline, operation_id=operation_id, page=page, ui_xml=ui_xml,
        )
        if page.kind != PageKind.CHAT or not (
            page.activity or ""
        ).endswith("ChatRoomActivity"):
            return ChatShortcutResult(
                action="resume", status="not_chat_page", reason=None, clicks=0,
                page_before=page, page_after=None, before=before_evidence, after=None,
                conversation_key=_conversation_key(ui_xml),
                surface="inline_attachment_request",
            )
        try:
            messages._verify_chat_identity(
                actions, ui_xml, ref, page, operation_id, require_all=True,
            )
        except BossActionError as error:
            raise BossActionError(
                reason=error.reason, page=page,
                trace_id=getattr(error, "trace_id", None) or actions.device.trace.trace_id,
                operation_id=operation_id, effect_may_have_occurred=False,
            ) from error
        except (ET.ParseError, ValueError) as error:
            raise BossActionError(
                reason="invalid_page", page=page,
                trace_id=actions.device.trace.trace_id, operation_id=operation_id,
                effect_may_have_occurred=False,
            ) from error
        target = inline_attachment_consent_target(ui_xml)
    key = _conversation_key(ui_xml)
    assert target is not None and before_evidence is not None
    if target.status == "absent":
        return ChatShortcutResult(
            action="resume", status="inline_absent", reason=None, clicks=0,
            page_before=page, page_after=None, before=before_evidence, after=None,
            conversation_key=key, surface="inline_attachment_request",
        )
    if target.status != "ready" or target.consent_bounds is None:
        return ChatShortcutResult(
            action="resume",
            status="inline_ambiguous" if target.status == "ambiguous" else "inline_unavailable",
            reason=target.reason, clicks=0,
            page_before=page, page_after=None, before=before_evidence, after=None,
            conversation_key=key, surface="inline_attachment_request",
        )
    messages._tap_node(actions, target.consent_bounds, page, deadline, operation_id)
    after_page, after_xml = navigation._read_after_effect(
        actions,
        deadline=deadline,
        operation_id=operation_id,
        previous_page=page,
        wait_s=3.0,
    )
    after = _after_capture(
        actions, deadline=deadline, operation_id=operation_id,
        page=after_page, ui_xml=after_xml,
    )
    status = "click_unconfirmed" if after_page.kind == PageKind.CHAT else "page_changed"
    return ChatShortcutResult(
        action="resume", status=status, reason=None, clicks=1,
        page_before=page, page_after=after_page, before=before_evidence, after=after,
        conversation_key=key, surface="inline_attachment_request",
    )


def _identity_outcome(
    expected: str | None, before_key: str | None, after_key: str | None
) -> tuple[str, str | None, str | None]:
    """按可选期望键核对关闭后会话；缺字段时不冒充已核对。"""

    if expected is not None:
        if after_key is None:
            return "closed_unverified", "identity_unavailable", "unavailable"
        if after_key != expected:
            return "closed_unverified", "identity_mismatch", "mismatch"
        return "closed", None, "verified"
    if before_key is not None and after_key is not None:
        if before_key != after_key:
            return "closed_unverified", "identity_mismatch", "mismatch"
        return "closed", None, "verified"
    if after_key is None:
        return "closed_unverified", "identity_unavailable", "unavailable"
    return "closed", None, "unchecked"


def confirm_chat_shortcut(
    actions: BossActions,
    action: str,
    *,
    deadline: float,
    operation_id: str,
    before: RecoveryEvidence | None = None,
) -> ChatShortcutResult:
    """在真实弹窗内按唯一确定语义点击一次，并重读实际页面。

    只接受 ``CONFIRM_LABELS`` 中的确定语义，且必须来自最外层真实弹窗子树；
    聊天消息内嵌卡里的同名按钮不算弹窗目标。点击前再次核对候选唯一性和
    标签语义，未知或歧义时零点。``before`` 可选传入紧邻点击动作刚取得的
    弹窗证据：核对前台包、Activity、弹窗分类与动作绑定语义后再复用，任一
    不满足即回退完整读取，绝不把旧帧当当前授权。
    """

    if action not in SHORTCUT_LABELS:
        raise ValueError("action must be resume, wechat or phone")
    reused = _reusable_evidence(
        actions, before, expected_kind=PageKind.DIALOG,
        deadline=deadline, operation_id=operation_id,
    )
    if reused is not None and not _confirm_semantics_ready(action, reused[1]):
        reused = None
    if reused is not None:
        page, ui_xml, before_evidence = reused
    else:
        page, ui_xml = navigation._read_page(
            actions, deadline=deadline, operation_id=operation_id
        )
        before_evidence = _capture(
            actions, deadline=deadline, operation_id=operation_id, page=page, ui_xml=ui_xml
        )
    before_key = _conversation_key(ui_xml) if ui_xml is not None else None
    if page.kind != PageKind.DIALOG or ui_xml is None:
        return ChatShortcutResult(
            action=action, status="not_dialog_page", reason=None, clicks=0,
            page_before=page, page_after=None, before=before_evidence, after=None,
            conversation_key=before_key,
        )
    candidates = [
        item for item in recovery.dialog_candidates(ui_xml)
        if item.label in CONFIRM_LABELS
    ]
    resume_dialog = any(navigation.is_resume_confirmation(root)
                        for root in navigation.dialog_roots(ET.fromstring(ui_xml)))
    if (action == "resume") != resume_dialog:
        candidates = []
    if not candidates:
        return ChatShortcutResult(
            action=action, status="confirm_unavailable", reason=None, clicks=0,
            page_before=page, page_after=None, before=before_evidence, after=None,
            conversation_key=before_key,
        )
    if len(candidates) > 1 or candidates[0].ambiguous:
        return ChatShortcutResult(
            action=action, status="confirm_ambiguous", reason=None, clicks=0,
            page_before=page, page_after=None, before=before_evidence, after=None,
            conversation_key=before_key,
        )

    messages._tap_node(actions, candidates[0].bounds, page, deadline, operation_id)
    after_page, after_xml = navigation._read_after_effect(
        actions,
        deadline=deadline,
        operation_id=operation_id,
        previous_page=page,
        wait_s=3.0,
    )
    after = _after_capture(
        actions, deadline=deadline, operation_id=operation_id,
        page=after_page, ui_xml=after_xml,
    )
    after_key = _conversation_key(after_xml) if after_xml is not None else None
    status, reason, identity = _identity_outcome(None, before_key, after_key)
    if after_page.kind != PageKind.CHAT:
        status = "page_changed"
    return ChatShortcutResult(
        action=action, status=status, reason=reason, clicks=1,
        page_before=page, page_after=after_page, before=before_evidence, after=after,
        conversation_key=after_key or before_key, identity=identity,
    )


def cancel_chat_shortcut(
    actions: BossActions,
    *,
    deadline: float,
    operation_id: str,
    expected_conversation: str | None = None,
) -> ChatShortcutResult:
    """按当前页面关闭入口预览：显式取消一次，或确认已回到原聊天。"""

    page, ui_xml = navigation._read_page(
        actions, deadline=deadline, operation_id=operation_id
    )
    before = _capture(
        actions, deadline=deadline, operation_id=operation_id, page=page, ui_xml=ui_xml
    )
    before_key = _conversation_key(ui_xml) if ui_xml is not None else None
    if page.kind == PageKind.CHAT:
        status, reason, identity = _identity_outcome(
            expected_conversation, before_key, before_key
        )
        return ChatShortcutResult(
            action="cancel", status="already_closed", reason=reason, clicks=0,
            page_before=page, page_after=page, before=before, after=before,
            conversation_key=before_key, identity=identity,
        )
    if page.kind != PageKind.DIALOG or ui_xml is None:
        return ChatShortcutResult(
            action="cancel", status="not_dialog_or_chat", reason=None, clicks=0,
            page_before=page, page_after=None, before=before, after=None,
            conversation_key=before_key,
        )

    candidates = [
        item for item in recovery.dialog_candidates(ui_xml)
        if item.label in CANCEL_LABELS
    ]
    if not candidates:
        return ChatShortcutResult(
            action="cancel", status="cancel_unavailable", reason=None, clicks=0,
            page_before=page, page_after=None, before=before, after=None,
            conversation_key=before_key,
        )
    if len(candidates) > 1 or candidates[0].ambiguous:
        return ChatShortcutResult(
            action="cancel", status="cancel_ambiguous", reason=None, clicks=0,
            page_before=page, page_after=None, before=before, after=None,
            conversation_key=before_key,
        )

    messages._tap_node(actions, candidates[0].bounds, page, deadline, operation_id)
    after_page, after_xml = navigation._read_after_effect(
        actions,
        deadline=deadline,
        operation_id=operation_id,
        previous_page=page,
        wait_s=3.0,
    )
    after = _after_capture(
        actions, deadline=deadline, operation_id=operation_id,
        page=after_page, ui_xml=after_xml,
    )
    if after_page.kind != PageKind.CHAT:
        return ChatShortcutResult(
            action="cancel", status="page_changed", reason=None, clicks=1,
            page_before=page, page_after=after_page, before=before, after=after,
            conversation_key=before_key, identity=None,
        )
    after_key = _conversation_key(after_xml) if after_xml is not None else None
    status, reason, identity = _identity_outcome(
        expected_conversation, before_key, after_key
    )
    return ChatShortcutResult(
        action="cancel", status=status, reason=reason, clicks=1,
        page_before=page, page_after=after_page, before=before, after=after,
        conversation_key=after_key, identity=identity,
    )


__all__ = [
    "CANCEL_LABELS",
    "CONFIRM_LABELS",
    "InlineAttachmentConsent",
    "SHORTCUT_LABELS",
    "cancel_chat_shortcut",
    "confirm_chat_shortcut",
    "inline_attachment_consent_target",
    "tap_chat_shortcut",
    "tap_inline_attachment_consent",
]
