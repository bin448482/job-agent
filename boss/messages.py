"""读取 BOSS 会话列表和当前聊天视口，不生成、发送或持久化业务消息。"""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any, Generic, TypeVar

from device.interface import DeviceError, DeviceKey

from . import navigation
from .types import BossActionError, PageKind, PageState

if False:  # pragma: no cover - 仅帮助静态类型工具避免循环导入。
    from .actions import BossActions


class ConversationFilterMode(str, Enum):
    """表示会话列表实际选择的筛选项。"""

    ALL = "all"
    UNREAD = "unread"
    READ = "read"


# 集成层可使用更短的合同名称；两者保持同一枚举值。
ConversationFilter = ConversationFilterMode


class ConversationKind(str, Enum):
    """表示会话行是 HR、系统通知或无法确认的对象。"""

    HR = "hr"
    SYSTEM = "system"
    UNKNOWN = "unknown"


class MessageDirection(str, Enum):
    """表示消息的可观察方向；没有足够证据时保持 unknown。"""

    INBOUND = "inbound"
    OUTBOUND = "outbound"
    SYSTEM = "system"
    UNKNOWN = "unknown"


class MessageType(str, Enum):
    """表示消息内容的可观察载体。"""

    TEXT = "text"
    CARD = "card"
    IMAGE = "image"
    VOICE = "voice"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ConversationRef:
    """保存可复核的会话身份，不把内容哈希当成平台稳定 ID。"""

    stable_id: str | None = None
    contact: str | None = None
    company: str | None = None
    job: str | None = None
    locator: str | None = None
    identity_ambiguous: bool = False


@dataclass(frozen=True)
class ConversationSummary:
    """保存当前会话行在视口内能观察到的字段和未读证据。"""

    ref: ConversationRef
    preview: str | None = None
    timestamp_text: str | None = None
    timestamp: str | None = None
    unread: bool | None = None
    unread_count: int | None = None
    kind: ConversationKind = ConversationKind.UNKNOWN
    bounds: tuple[int, int, int, int] | None = None
    raw_labels: tuple[str, ...] = ()

    @property
    def category(self) -> ConversationKind:
        """返回兼容字段名，语义与 kind 相同。"""

        return self.kind


T = TypeVar("T")


@dataclass(frozen=True)
class ListPage(Generic[T]):
    """表示当前视口列表，明确边界证据但不声称已取得全量。"""

    items: tuple[T, ...]
    viewport: str | None = None
    top_evidence: str | None = None
    bottom_evidence: str | None = None
    changed: bool | None = None
    filter_mode: ConversationFilterMode | None = None
    page: PageState | None = None

    @property
    def top_reached(self) -> bool | None:
        """返回是否有明确到达列表顶部的证据。"""

        return None if self.top_evidence is None else self.top_evidence == "top_visible"

    @property
    def bottom_reached(self) -> bool | None:
        """返回是否有明确到达列表底部的证据。"""

        return None if self.bottom_evidence is None else self.bottom_evidence == "bottom_visible"


@dataclass(frozen=True)
class Message:
    """保存当前视口内一条消息的方向、类型、时间和顺序。"""

    message_id: str | None = None
    direction: MessageDirection = MessageDirection.UNKNOWN
    type: MessageType = MessageType.UNKNOWN
    content: str | None = None
    timestamp_text: str | None = None
    order: int = 0
    bounds: tuple[int, int, int, int] | None = None


@dataclass(frozen=True)
class ConversationView:
    """表示当前聊天视口及可用于后续核对的上下文引用。"""

    ref: ConversationRef | None
    messages: tuple[Message, ...]
    read_scope: str
    latest_tail_visible: bool | None = None
    missing_or_truncated: tuple[str, ...] = ()
    context_ref: str | None = None
    unread_effect: str | None = None
    overlap_evidence: tuple[str, ...] = ()
    page: PageState | None = None

    @property
    def scope(self) -> str:
        """返回兼容字段名，明确读取范围仍是当前视口。"""

        return self.read_scope

    @property
    def context_reference(self) -> str | None:
        """返回供未来发送动作核对的上下文引用。"""

        return self.context_ref


@dataclass(frozen=True)
class _Node:
    """保存解析 XML 节点所需的非正文结构。"""

    element: ET.Element
    labels: tuple[str, ...]
    bounds: tuple[int, int, int, int] | None
    parent: ET.Element | None


_TIME_RE = re.compile(
    r"(?:\d{1,2}:\d{2}|昨天|前天|今天|刚刚|\d{1,2}月\d{1,2}日|\d{4}[-/]\d{1,2}[-/]\d{1,2})"
)
_COUNT_RE = re.compile(r"^\s*(\d{1,4})\s*$")
_FILTER_LABELS = {
    ConversationFilterMode.ALL: ("全部", "all"),
    ConversationFilterMode.UNREAD: ("未读", "unread"),
    ConversationFilterMode.READ: ("已读", "read"),
}
_SYSTEM_MARKERS = ("发布了新职位", "新职位", "系统通知", "系统消息", "system", "new job")
_ID_ATTRIBUTES = ("conversation-id", "conversation_id", "stable-id", "stable_id", "data-id", "data_id")


def _remaining(actions: BossActions, deadline: float, operation_id: str, page: PageState | None) -> float:
    """返回共享操作预算的剩余时间，耗尽时不再派发设备动作。"""

    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise BossActionError(
            reason="timeout",
            page=page,
            trace_id=actions.device.trace.trace_id,
            operation_id=operation_id,
        )
    return remaining


def _error(
    actions: BossActions,
    reason: str,
    operation_id: str,
    page: PageState | None,
    *,
    effect: bool = False,
    device_error: DeviceError | None = None,
) -> BossActionError:
    """把消息动作失败关联到当前 BOSS trace 和最近页面。"""

    return BossActionError(
        reason=reason,
        page=page,
        trace_id=actions.device.trace.trace_id,
        operation_id=operation_id,
        effect_may_have_occurred=effect or bool(
            device_error and device_error.effect_may_have_occurred
        ),
        device_operation_id=device_error.operation_id if device_error else None,
    )


def _read_page(
    actions: BossActions, deadline: float, operation_id: str
) -> tuple[PageState, str | None]:
    """通过既有 navigation helper 读取当前页面和 XML。"""

    try:
        return navigation._read_page(actions, deadline=deadline, operation_id=operation_id)
    except DeviceError as error:
        raise _error(actions, error.reason, operation_id, None, device_error=error) from error


def _parse_bounds(value: str | None) -> tuple[int, int, int, int] | None:
    """解析 Android bounds，非法或空值保持缺失。"""

    if not value:
        return None
    match = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", value)
    if not match:
        return None
    result = tuple(int(item) for item in match.groups())
    return result if result[0] < result[2] and result[1] < result[3] else None


def _tree(xml: str) -> tuple[ET.Element, tuple[_Node, ...], dict[ET.Element, ET.Element]]:
    """解析 XML 并建立父节点关系，避免把正文写入 trace。"""

    root = ET.fromstring(xml)
    parents = {child: parent for parent in root.iter() for child in parent}
    nodes = tuple(
        _Node(
            element=node,
            labels=tuple(
                value
                for name in ("text", "content-desc", "content_description")
                if (value := node.attrib.get(name, "").strip())
            ),
            bounds=_parse_bounds(node.attrib.get("bounds")),
            parent=parents.get(node),
        )
        for node in root.iter()
    )
    return root, nodes, parents


def _all_labels(element: ET.Element) -> tuple[str, ...]:
    """提取节点及其后代的显示标签，保留重复出现的消息文本顺序。"""

    labels: list[str] = []
    for node in element.iter():
        labels.extend(
            value
            for name in ("text", "content-desc", "content_description")
            if (value := node.attrib.get(name, "").strip())
        )
    return tuple(labels)


def _node_identity(element: ET.Element) -> str | None:
    """只采用 XML 明确提供的对象 ID，不用哈希或文本拼接伪造稳定 ID。"""

    for name in _ID_ATTRIBUTES:
        value = element.attrib.get(name, "").strip()
        if value:
            return value
    return None


def _subtree_identity(element: ET.Element) -> str | None:
    """在已确认的行或消息容器内查找显式身份属性。"""

    return next((_node_identity(node) for node in element.iter() if _node_identity(node)), None)


def _first_bounds(element: ET.Element) -> tuple[int, int, int, int] | None:
    """返回行或其第一个带边界后代的可点击区域。"""

    for node in element.iter():
        bounds = _parse_bounds(node.attrib.get("bounds"))
        if bounds is not None:
            return bounds
    return None


def _field_by_marker(element: ET.Element, tokens: tuple[str, ...]) -> str | None:
    """按资源标记提取公司或职位字段，缺少明确标记时不猜测。"""

    for node in element.iter():
        marker = " ".join(
            node.attrib.get(name, "") for name in ("resource-id", "content-desc", "class")
        ).casefold()
        if any(token.casefold() in marker for token in tokens):
            labels = _all_labels(node)
            if labels:
                return labels[-1]
    return None


def _selected_filter(root: ET.Element) -> ConversationFilterMode | None:
    """从 selected/checked/accessibility 状态读取实际选中筛选项。"""

    parents = {child: parent for parent in root.iter() for child in parent}
    for mode, labels in _FILTER_LABELS.items():
        for node in root.iter():
            node_labels = {
                node.attrib.get("text", "").strip().casefold(),
                node.attrib.get("content-desc", "").strip().casefold(),
            }
            if not any(label.casefold() in node_labels for label in labels):
                continue
            states: list[str] = []
            current: ET.Element | None = node
            while current is not None:
                states.extend(
                    current.attrib.get(name, "").casefold()
                    for name in ("selected", "checked", "checkable", "state-description", "content-desc")
                )
                current = parents.get(current)
            state = " ".join(states)
            if any(token in state for token in ("true", "选中", "selected", "checked", "当前")):
                return mode
    return None


def _label_mode(label: str) -> ConversationFilterMode | None:
    """把用户提供的筛选标签规范化为三种受支持模式。"""

    folded = label.strip().casefold()
    for mode, labels in _FILTER_LABELS.items():
        if folded in {item.casefold() for item in labels}:
            return mode
    return None


def _is_filter_node(node: ET.Element) -> bool:
    """判断节点是否只是筛选控件，避免误采为会话行。"""

    labels = _all_labels(node)
    return len(labels) == 1 and _label_mode(labels[0]) is not None


def _row_candidates(root: ET.Element, parents: dict[ET.Element, ET.Element]) -> tuple[ET.Element, ...]:
    """收集会话行容器，优先使用明确可点击或 item/row 资源节点。"""

    candidates: list[ET.Element] = []
    for node in root.iter():
        resource = node.attrib.get("resource-id", "").casefold()
        clickable = node.attrib.get("clickable", "").casefold() == "true"
        labels = _all_labels(node)
        if not labels or _is_filter_node(node):
            continue
        if node.attrib.get("scrollable", "").casefold() == "true":
            continue
        if any(token in resource for token in ("message_item", "chat_item", "msg_item", "row", "item")) or _node_identity(node):
            candidates.append(node)
        elif clickable and len(labels) >= 1 and not any(
            _label_mode(label) is not None for label in labels
        ):
            candidates.append(node)

    # 只保留最外层候选，避免同一行的可点击文字和行容器重复出现。
    result: list[ET.Element] = []
    candidate_set = set(candidates)
    for node in candidates:
        parent = parents.get(node)
        nested = False
        while parent is not None:
            if parent in candidate_set:
                nested = True
                break
            parent = parents.get(parent)
        if not nested:
            result.append(node)
    return tuple(result)


def _first_time(labels: tuple[str, ...]) -> str | None:
    """返回行内第一个时间原文，不把无法解析的文案改写成时间。"""

    return next((label for label in labels if _TIME_RE.search(label)), None)


def _badge(node: ET.Element) -> tuple[bool | None, int | None]:
    """读取显式未读角标；没有角标证据时返回 unknown。"""

    for name in ("unread", "has-unread", "has_unread"):
        value = node.attrib.get(name, "").casefold()
        if value in {"true", "yes", "1"}:
            count = None
            for count_name in ("unread-count", "unread_count", "badge-count", "badge_count"):
                raw_count = node.attrib.get(count_name, "").strip()
                if raw_count.isdigit():
                    count = int(raw_count)
                    break
            return True, count
        if value in {"false", "no", "0"}:
            return False, 0
    for child in node.iter():
        resource = child.attrib.get("resource-id", "").casefold()
        labels = _all_labels(child)
        marker = " ".join((resource, child.attrib.get("class", ""), child.attrib.get("type", ""), *labels)).casefold()
        if not any(token in marker for token in ("badge", "unread", "未读", "消息数")):
            continue
        value = next((label for label in labels if _COUNT_RE.fullmatch(label)), None)
        if value is not None:
            count = int(value)
            return count > 0, count
        if child.attrib.get("visible-to-user", "true").casefold() == "false":
            return False, 0
        return True, None
    return None, None


def _summary_from_row(row: ET.Element, index: int) -> ConversationSummary:
    """把一个 XML 行转换为会话事实，重复文本仍保留为不同顺序项。"""

    labels = _all_labels(row)
    stable_id = _subtree_identity(row)
    contact = labels[0] if labels else None
    company = _field_by_marker(row, ("company", "公司"))
    job = _field_by_marker(row, ("job", "position", "职位", "岗位"))
    timestamp_text = _first_time(labels)
    preview_candidates = [label for label in labels if label != contact and label != timestamp_text]
    preview = preview_candidates[-1] if preview_candidates else None
    marker_text = " ".join(labels).casefold()
    if any(marker.casefold() in marker_text for marker in _SYSTEM_MARKERS):
        kind = ConversationKind.SYSTEM
    elif contact or preview:
        kind = ConversationKind.HR
    else:
        kind = ConversationKind.UNKNOWN
    unread, unread_count = _badge(row)
    bounds = _first_bounds(row)
    locator = f"bounds:{','.join(str(value) for value in bounds)}" if bounds else f"row:{index}"
    ref = ConversationRef(
        stable_id=stable_id,
        contact=contact,
        company=company,
        job=job,
        locator=locator,
    )
    return ConversationSummary(
        ref=ref,
        preview=preview,
        timestamp_text=timestamp_text,
        timestamp=timestamp_text,
        unread=unread,
        unread_count=unread_count,
        kind=kind,
        bounds=bounds,
        raw_labels=labels,
    )


def _mark_ambiguity(items: tuple[ConversationSummary, ...]) -> tuple[ConversationSummary, ...]:
    """标记相同可见身份的重复行，不折叠其出现次数和顺序。"""

    keys: dict[tuple[Any, ...], int] = {}
    for item in items:
        # 稳定 ID 只帮助单行定位；缺少公司/职位证据时，相同联系人文本仍然歧义。
        key = (item.ref.contact, item.ref.company, item.ref.job)
        if key != (None, None, None):
            keys[key] = keys.get(key, 0) + 1
    return tuple(
        replace(item, ref=replace(item.ref, identity_ambiguous=True))
        if keys.get((item.ref.contact, item.ref.company, item.ref.job), 0) > 1
        else item
        for item in items
    )


def _list_page(page: PageState, xml: str) -> ListPage[ConversationSummary]:
    """解析当前消息列表并附带可解释的视口边界证据。"""

    root, _, parents = _tree(xml)
    rows = _row_candidates(root, parents)
    items = _mark_ambiguity(tuple(_summary_from_row(row, index) for index, row in enumerate(rows)))
    scrollable = next(
        (node for node in root.iter() if node.attrib.get("scrollable", "").casefold() == "true"),
        None,
    )
    viewport = scrollable.attrib.get("resource-id") if scrollable is not None else None
    if viewport is None and scrollable is not None:
        viewport = scrollable.attrib.get("bounds")
    top_evidence = "top_visible" if any(
        token in " ".join(_all_labels(node)).casefold() for node in root.iter() for token in ("没有更多", "顶部", "top")
    ) else None
    bottom_evidence = "bottom_visible" if any(
        token in " ".join(_all_labels(node)).casefold() for node in root.iter() for token in ("没有更多", "底部", "bottom")
    ) else None
    return ListPage(
        items=items,
        viewport=viewport,
        top_evidence=top_evidence,
        bottom_evidence=bottom_evidence,
        filter_mode=_selected_filter(root),
        page=page,
    )


def _require_messages(
    actions: BossActions, page: PageState, operation_id: str
) -> None:
    """要求当前页面是已识别的消息列表。"""

    if page.kind != PageKind.MESSAGES:
        raise _error(actions, "unsupported_page", operation_id, page)


def set_conversation_filter(
    actions: BossActions,
    mode: ConversationFilterMode | str,
    *,
    deadline: float,
    operation_id: str,
) -> ListPage[ConversationSummary]:
    """选择 all/unread/read 并核对实际选中状态和当前列表视口。"""

    try:
        normalized = ConversationFilterMode(mode)
    except (TypeError, ValueError) as error:
        raise ValueError("mode must be all, unread, or read") from error
    page, xml = _read_page(actions, deadline, operation_id)
    _require_messages(actions, page, operation_id)
    if xml is None:
        raise _error(actions, "invalid_page", operation_id, page)
    labels = _FILTER_LABELS[normalized]
    points = tuple(point for label in labels for point in navigation._tap_points(xml, label))
    if not points:
        raise _error(actions, "target_unavailable", operation_id, page)
    if len(set(points)) > 1:
        raise _error(actions, "target_ambiguous", operation_id, page)
    point = points[0]
    try:
        size = actions.device.get_screen_size(
            timeout_s=_remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
        if not (0 <= point[0] < size.width and 0 <= point[1] < size.height):
            raise _error(actions, "target_out_of_bounds", operation_id, page)
        actions.device.tap(
            point[0], point[1],
            timeout_s=_remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
    except DeviceError as error:
        raise _error(actions, error.reason, operation_id, page, effect=True, device_error=error) from error
    new_page, new_xml = _read_page(actions, deadline, operation_id)
    _require_messages(actions, new_page, operation_id)
    if new_xml is None:
        raise _error(actions, "filter_not_confirmed", operation_id, new_page, effect=True)
    result = _list_page(new_page, new_xml)
    if result.filter_mode != normalized:
        raise _error(actions, "filter_not_confirmed", operation_id, new_page, effect=True)
    return result


def read_conversation_list(
    actions: BossActions, *, deadline: float, operation_id: str
) -> ListPage[ConversationSummary]:
    """读取当前会话列表视口，不把筛选模式或角标当作 HR 身份证据。"""

    page, xml = _read_page(actions, deadline, operation_id)
    _require_messages(actions, page, operation_id)
    if xml is None:
        raise _error(actions, "invalid_page", operation_id, page)
    return _list_page(page, xml)


def _swipe(
    actions: BossActions,
    page: PageState,
    *,
    direction: str,
    deadline: float,
    operation_id: str,
) -> None:
    """按内容方向滚动：down 浏览下方内容（手势上滑），up 浏览上方内容。"""

    if not isinstance(direction, str):
        raise ValueError("direction must be up or down")
    normalized = direction.strip().casefold()
    if normalized not in {"up", "down", "forward", "backward"}:
        raise ValueError("direction must be up or down")
    if normalized == "forward":
        normalized = "down"
    if normalized == "backward":
        normalized = "up"
    try:
        size = actions.device.get_screen_size(
            timeout_s=_remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
        x = size.width // 2
        top = max(1, int(size.height * 0.25))
        bottom = max(top + 1, int(size.height * 0.75))
        # 内容向下/后续：手指上滑；内容向上/较早：手指下滑。
        y1, y2 = (bottom, top) if normalized == "down" else (top, bottom)
        actions.device.swipe(
            x, y1, x, y2, 300,
            timeout_s=_remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
    except DeviceError as error:
        raise _error(actions, error.reason, operation_id, page, effect=True, device_error=error) from error


def scroll_conversations(
    actions: BossActions,
    direction: str,
    *,
    deadline: float,
    operation_id: str,
) -> ListPage[ConversationSummary]:
    """按内容方向滚动会话列表一次并读取新视口；down 表示浏览下方内容。"""

    page, before_xml = _read_page(actions, deadline, operation_id)
    _require_messages(actions, page, operation_id)
    if before_xml is None:
        raise _error(actions, "invalid_page", operation_id, page)
    before = _list_page(page, before_xml)
    _swipe(actions, page, direction=direction, deadline=deadline, operation_id=operation_id)
    new_page, xml = _read_page(actions, deadline, operation_id)
    _require_messages(actions, new_page, operation_id)
    if xml is None:
        raise _error(actions, "invalid_page", operation_id, new_page, effect=True)
    after = _list_page(new_page, xml)
    before_keys = tuple((item.ref, item.raw_labels) for item in before.items)
    after_keys = tuple((item.ref, item.raw_labels) for item in after.items)
    return replace(after, changed=before_keys != after_keys)


def _match_ref(summary: ConversationSummary, ref: ConversationRef | str) -> bool:
    """按显式 ID 或可复核字段匹配会话，不用哈希或仅下标定位。"""

    if isinstance(ref, str):
        return ref in {summary.ref.stable_id, summary.ref.contact, summary.ref.locator}
    if ref.locator is not None:
        return summary.ref.locator == ref.locator
    if ref.stable_id is not None:
        return summary.ref.stable_id == ref.stable_id
    fields = (ref.contact, ref.company, ref.job)
    available = (summary.ref.contact, summary.ref.company, summary.ref.job)
    specified = [(value, actual) for value, actual in zip(fields, available) if value is not None]
    return bool(specified) and all(value == actual for value, actual in specified)


def _message_direction(node: ET.Element, labels: tuple[str, ...]) -> MessageDirection:
    """从显式方向属性、左右样式或发送者标签读取消息方向。"""

    marker = " ".join(
        [node.attrib.get(name, "") for name in ("direction", "from", "sender", "resource-id", "class")]
        + list(labels)
    ).casefold()
    if any(token in marker for token in ("outbound", "outgoing", "sent", "right", "我方", "我：", "我:")):
        return MessageDirection.OUTBOUND
    if any(token in marker for token in ("inbound", "incoming", "received", "left", "对方", "hr")):
        return MessageDirection.INBOUND
    if any(token in marker for token in ("system", "系统")):
        return MessageDirection.SYSTEM
    return MessageDirection.UNKNOWN


def _message_type(node: ET.Element, labels: tuple[str, ...]) -> MessageType:
    """从 UI 资源或内容类型识别文本、卡片、图片和语音消息。"""

    marker = " ".join(
        [node.attrib.get(name, "") for name in ("type", "resource-id", "class", "content-desc")]
        + list(labels)
    ).casefold()
    if any(token in marker for token in ("card", "职位卡", "job_card")):
        return MessageType.CARD
    if any(token in marker for token in ("image", "图片", "photo")):
        return MessageType.IMAGE
    if any(token in marker for token in ("voice", "语音", "audio")):
        return MessageType.VOICE
    if labels:
        return MessageType.TEXT
    return MessageType.UNKNOWN


def _message_nodes(root: ET.Element) -> tuple[ET.Element, ...]:
    """收集聊天气泡或消息容器，保留重复正文的顺序。"""

    nodes: list[ET.Element] = []
    for node in root.iter():
        marker = " ".join(
            node.attrib.get(name, "") for name in ("resource-id", "class", "type", "content-desc")
        ).casefold()
        labels = _all_labels(node)
        if not labels and not any(token in marker for token in ("message", "bubble", "card", "voice", "image")):
            continue
        if any(token in marker for token in ("message", "bubble", "chat_item", "card", "voice", "image")):
            nodes.append(node)
        elif node.attrib.get("resource-id", "").casefold().endswith(("text", "textview")) and labels:
            nodes.append(node)
    return tuple(nodes)


def _view_from_xml(page: PageState, xml: str, ref: ConversationRef | None) -> ConversationView:
    """解析当前聊天 XML，明确这是视口读取而非全历史。"""

    root, _, _ = _tree(xml)
    messages: list[Message] = []
    for order, node in enumerate(_message_nodes(root)):
        labels = _all_labels(node)
        content = "\n".join(labels) if labels else None
        timestamp = _first_time(labels)
        messages.append(
            Message(
                message_id=_node_identity(node),
                direction=_message_direction(node, labels),
                type=_message_type(node, labels),
                content=content,
                timestamp_text=timestamp,
                order=order,
                bounds=_parse_bounds(node.attrib.get("bounds")),
            )
        )
    marker = " ".join(label for node in root.iter() for label in _all_labels(node)).casefold()
    latest: bool | None = None
    if any(token in marker for token in ("最新", "回到底部", "at_bottom", "bottom_visible")):
        latest = True
    elif any(token in marker for token in ("还有更早", "加载更多", "older", "top_visible")):
        latest = False
    missing: list[str] = []
    if not messages:
        missing.append("no_message_nodes_observed")
    if any(message.type == MessageType.UNKNOWN for message in messages):
        missing.append("message_type_unresolved")
    context_ref = ";".join(
        f"{message.order}:{message.message_id or 'unidentified'}:{message.direction.value}:{message.type.value}"
        for message in messages
    )
    return ConversationView(
        ref=ref,
        messages=tuple(messages),
        read_scope="current_viewport",
        latest_tail_visible=latest,
        missing_or_truncated=tuple(missing),
        context_ref=context_ref or None,
        page=page,
    )


def open_conversation(
    actions: BossActions,
    ref: ConversationRef | str,
    *,
    deadline: float,
    operation_id: str,
) -> ConversationView:
    """从当前列表按身份重定位并打开会话，记录未读角标可能被消耗。"""

    if not isinstance(ref, (ConversationRef, str)):
        raise ValueError("ref must be ConversationRef or str")
    page, xml = _read_page(actions, deadline, operation_id)
    _require_messages(actions, page, operation_id)
    if xml is None:
        raise _error(actions, "invalid_page", operation_id, page)
    listing = _list_page(page, xml)
    matches = [item for item in listing.items if _match_ref(item, ref)]
    if not matches:
        raise _error(actions, "target_unavailable", operation_id, page)
    if len(matches) > 1 or matches[0].ref.identity_ambiguous:
        raise _error(actions, "target_ambiguous", operation_id, page)
    item = matches[0]
    if isinstance(ref, ConversationRef) and ref.stable_id is None and ref.locator is None and not (
        ref.company or ref.job
    ):
        raise _error(actions, "target_ambiguous", operation_id, page)
    if item.bounds is None:
        raise _error(actions, "target_unavailable", operation_id, page)
    point = ((item.bounds[0] + item.bounds[2]) // 2, (item.bounds[1] + item.bounds[3]) // 2)
    try:
        size = actions.device.get_screen_size(
            timeout_s=_remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
        if not (0 <= point[0] < size.width and 0 <= point[1] < size.height):
            raise _error(actions, "target_out_of_bounds", operation_id, page)
        actions.device.tap(
            point[0], point[1],
            timeout_s=_remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
    except DeviceError as error:
        raise _error(actions, error.reason, operation_id, page, effect=True, device_error=error) from error
    try:
        new_page, new_xml = navigation._read_after_effect(
            actions,
            deadline=deadline,
            operation_id=operation_id,
            previous_page=page,
        )
    except DeviceError as error:
        raise _error(actions, error.reason, operation_id, page, effect=True, device_error=error) from error
    if new_page.kind != PageKind.CHAT:
        raise _error(actions, "navigation_not_confirmed", operation_id, new_page, effect=True)
    if new_xml is None:
        raise _error(actions, "invalid_page", operation_id, new_page, effect=True)
    view = _view_from_xml(new_page, new_xml, item.ref)
    return replace(
        view,
        unread_effect=("may_have_been_consumed" if item.unread is not False else "not_observed_unread"),
    )


def read_conversation(
    actions: BossActions, *, deadline: float, operation_id: str
) -> ConversationView:
    """只读取当前聊天视口，保留消息方向、类型、顺序和最新尾部证据。"""

    page, xml = _read_page(actions, deadline, operation_id)
    if page.kind != PageKind.CHAT:
        raise _error(actions, "unsupported_page", operation_id, page)
    if xml is None:
        raise _error(actions, "invalid_page", operation_id, page)
    return _view_from_xml(page, xml, None)


def _message_overlap(messages: tuple[Message, ...]) -> tuple[str, ...]:
    """生成仅用于重叠核对的可读证据，不宣称其为稳定消息 ID。"""

    return tuple(
        f"{message.order}:{message.timestamp_text or ''}:{message.direction.value}:{message.content or ''}"
        for message in messages
    )


def scroll_conversation(
    actions: BossActions,
    direction: str,
    *,
    deadline: float,
    operation_id: str,
) -> ConversationView:
    """按内容方向滚动聊天视口一次；down 浏览后续内容并保留重叠核对依据。"""

    page, xml = _read_page(actions, deadline, operation_id)
    if page.kind != PageKind.CHAT:
        raise _error(actions, "unsupported_page", operation_id, page)
    if xml is None:
        raise _error(actions, "invalid_page", operation_id, page)
    before = _view_from_xml(page, xml, None)
    _swipe(actions, page, direction=direction, deadline=deadline, operation_id=operation_id)
    new_page, new_xml = _read_page(actions, deadline, operation_id)
    if new_page.kind != PageKind.CHAT:
        raise _error(actions, "navigation_not_confirmed", operation_id, new_page, effect=True)
    if new_xml is None:
        raise _error(actions, "invalid_page", operation_id, new_page, effect=True)
    after = _view_from_xml(new_page, new_xml, None)
    before_keys = set(_message_overlap(before.messages))
    overlap = tuple(key for key in _message_overlap(after.messages) if key in before_keys)
    return replace(after, overlap_evidence=overlap)


__all__ = [
    "ConversationFilterMode",
    "ConversationFilter",
    "ConversationKind",
    "ConversationRef",
    "ConversationSummary",
    "ListPage",
    "Message",
    "MessageDirection",
    "MessageType",
    "ConversationView",
    "open_conversation",
    "read_conversation",
    "read_conversation_list",
    "scroll_conversation",
    "scroll_conversations",
    "set_conversation_filter",
]
