"""读取 BOSS 会话列表和当前聊天视口，不生成、发送或持久化业务消息。"""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from enum import Enum
from hashlib import sha256
from typing import TYPE_CHECKING, Any

from device.interface import DeviceError

from . import navigation
from .types import BossActionError, ListPage, PageKind, PageState

if TYPE_CHECKING:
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
    unread_evidence: str = "no_visible_unread_marker"
    kind_evidence: tuple[str, ...] = ()
    row_evidence: tuple[str, ...] = ()

    @property
    def category(self) -> ConversationKind:
        """返回兼容字段名，语义与 kind 相同。"""

        return self.kind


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

    history_start_visible: bool = False

    @property
    def scope(self) -> str:
        """返回兼容字段名，明确读取范围仍是当前视口。"""

        return self.read_scope

    @property
    def context_reference(self) -> str | None:
        """返回供未来发送动作核对的上下文引用。"""

        return self.context_ref


@dataclass(frozen=True)
class ConversationStartResult:
    """区分新沟通与进入已有会话，并保留本轮发送前可见的消息。"""

    ref: ConversationRef
    mode: str
    initial_messages: tuple[Message, ...]
    page: PageState


@dataclass(frozen=True)
class SendTextResult:
    """分别报告本轮消息发送核验和输入法恢复结果，不包含消息正文。"""

    status: str
    reason: str | None
    new_outbound_messages: int
    input_method_prepare: str
    input_method_restore: str
    page: PageState | None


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

# 真机 2026-12-05 观察到消息列表顶部为“全部/新招呼/仅沟通/有交换”，
# 且节点不暴露 selected/checked，选中状态只能靠列表内容变化间接判断。
_EXTRA_FILTER_LABELS = ("新招呼", "仅沟通", "有交换")
_ALL_FILTER_LABELS = tuple(
    dict.fromkeys(label for labels in _FILTER_LABELS.values() for label in labels)
) + _EXTRA_FILTER_LABELS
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
        if node.attrib.get("visible-to-user", "true").casefold() == "false":
            continue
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
            if node.attrib.get("visible-to-user", "true").casefold() == "false":
                continue
            node_labels = {
                node.attrib.get("text", "").strip().casefold(),
                node.attrib.get("content-desc", "").strip().casefold(),
            }
            if not any(label.casefold() in node_labels for label in labels):
                continue
            selected = False
            current: ET.Element | None = node
            while current is not None:
                selected = selected or any(
                    current.attrib.get(name, "").strip().casefold()
                    in {"true", "1", "selected", "checked", "已选中", "选中"}
                    for name in ("selected", "checked")
                )
                state_description = current.attrib.get("state-description", "").strip().casefold()
                accessible_state = current.attrib.get("content-desc", "").strip().casefold()
                selected = selected or state_description in {"selected", "checked", "已选中", "选中", "当前"}
                english_states = set(re.findall(r"[a-z]+", accessible_state))
                selected = selected or any(
                    marker in accessible_state for marker in ("已选中", "当前选中")
                )
                selected = selected or (
                    bool(english_states & {"selected", "checked"})
                    and not bool(english_states & {"unselected", "unchecked", "not"})
                )
                current = parents.get(current)
            if selected:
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
    return len(labels) == 1 and (
        _label_mode(labels[0]) is not None or labels[0].strip() in _EXTRA_FILTER_LABELS
    )


def _available_filter_labels(root: ET.Element) -> tuple[str, ...]:
    """按屏幕横向顺序返回当前可见的筛选标签。"""

    found: list[tuple[int, str]] = []
    for node in root.iter():
        label = node.attrib.get("text", "").strip()
        if label not in _ALL_FILTER_LABELS:
            continue
        match = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.attrib.get("bounds", ""))
        if match:
            found.append((int(match.group(1)), label))
    ordered: list[str] = []
    for _, label in sorted(found):
        if label not in ordered:
            ordered.append(label)
    return tuple(ordered)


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


def _boundary_evidence(
    root: ET.Element, rows: tuple[ET.Element, ...]
) -> tuple[str | None, str | None]:
    """读取行以外明确显示的列表边界标签，避免把消息正文当作边界。"""

    row_descendants = {node for row in rows for node in row.iter()}
    labels = tuple(
        value
        for node in root.iter()
        if node not in row_descendants
        and node.attrib.get("visible-to-user", "true").casefold() != "false"
        for name in ("text", "content-desc", "content_description")
        if (value := node.attrib.get(name, "").strip())
    )
    folded = tuple(label.casefold() for label in labels)
    top = "top_visible" if any(
        "顶部" in label or label in {"top", "top_visible"} for label in folded
    ) else None
    bottom = "bottom_visible" if any(
        "没有更多" in label or "底部" in label or label in {"bottom", "bottom_visible"}
        for label in folded
    ) else None
    return top, bottom


def _badge(node: ET.Element) -> tuple[bool | None, int | None, str]:
    """读取可见 XML 未读标记及来源；没有可见证据时保持 unknown。"""

    signals: list[tuple[bool, int | None, str]] = []
    for name in ("unread", "has-unread", "has_unread"):
        value = node.attrib.get(name, "").casefold()
        if value in {"true", "yes", "1"}:
            signals.append((True, None, f"row_attribute:{name}"))
        elif value in {"false", "no", "0"}:
            signals.append((False, 0, f"row_attribute:{name}"))
    for name in ("unread-count", "unread_count", "badge-count", "badge_count"):
        raw_count = node.attrib.get(name, "").strip()
        if raw_count.isdigit():
            count = int(raw_count)
            signals.append((count > 0, count, f"row_attribute:{name}"))
    for child in node.iter():
        if child.attrib.get("visible-to-user", "true").casefold() == "false":
            continue
        resource = child.attrib.get("resource-id", "").casefold()
        labels = _all_labels(child)
        marker = " ".join((resource, child.attrib.get("class", ""), child.attrib.get("type", ""), *labels)).casefold()
        if not any(token in marker for token in ("badge", "unread", "未读", "消息数")):
            continue
        value = next((label for label in labels if _COUNT_RE.fullmatch(label)), None)
        if value is not None:
            count = int(value)
            signals.append((count > 0, count, "visible_badge_count"))
        else:
            signals.append((True, None, "visible_badge_marker"))
    if not signals:
        return None, None, "no_visible_unread_marker"
    if len({state for state, _, _ in signals}) > 1:
        return None, None, "conflicting_unread_markers"
    state = signals[0][0]
    count = next((value for _, value, _ in signals if value is not None), 0 if not state else None)
    evidence = "+".join(dict.fromkeys(source for _, _, source in signals))
    return state, count, evidence


def _summary_from_row(row: ET.Element, index: int) -> ConversationSummary:
    """把一个 XML 行转换为会话事实，重复文本仍保留为不同顺序项。"""

    labels = _all_labels(row)
    stable_id = _subtree_identity(row)
    explicit_contact = _field_by_marker(row, ("contact_name", "boss_name", "recruiter_name"))
    company = _field_by_marker(row, ("company", "公司"))
    job = _field_by_marker(row, ("job", "position", "职位", "岗位"))
    row_kind = " ".join(
        row.attrib.get(name, "") for name in ("kind", "category", "conversation-type")
    ).casefold()
    contact = explicit_contact or (labels[0] if labels and (company or job or row_kind in {"hr", "recruiter"}) else None)
    timestamp_text = _first_time(labels)
    preview_candidates = [label for label in labels if label != contact and label != timestamp_text]
    preview = preview_candidates[-1] if preview_candidates else None
    marker_text = " ".join(labels).casefold()
    kind_evidence: list[str] = []
    if row_kind in {"system", "notification"}:
        kind_evidence.append("explicit_system_type")
    if any(
        marker.casefold() in marker_text for marker in _SYSTEM_MARKERS
    ):
        kind_evidence.append("visible_system_marker")
    if kind_evidence:
        kind = ConversationKind.SYSTEM
    elif explicit_contact or company or job or row_kind in {"hr", "recruiter"}:
        kind = ConversationKind.HR
        if explicit_contact:
            kind_evidence.append("explicit_contact_field")
        if company:
            kind_evidence.append("explicit_company_field")
        if job:
            kind_evidence.append("explicit_job_field")
        if row_kind in {"hr", "recruiter"}:
            kind_evidence.append("explicit_hr_type")
    else:
        kind = ConversationKind.UNKNOWN
        kind_evidence.append("no_explicit_hr_or_system_evidence")
    unread, unread_count, unread_evidence = _badge(row)
    bounds = _first_bounds(row)
    locator = f"bounds:{','.join(str(value) for value in bounds)}" if bounds else f"row:{index}"
    row_evidence = []
    resource = row.attrib.get("resource-id", "").strip()
    if resource:
        row_evidence.append(f"container_resource_id:{resource}")
    if stable_id:
        row_evidence.append("explicit_stable_id")
    if bounds:
        row_evidence.append("visible_bounds")
    if not bounds:
        row_evidence.append("viewport_row_order_only")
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
        unread_evidence=unread_evidence,
        kind_evidence=tuple(kind_evidence),
        row_evidence=tuple(row_evidence),
    )


def _mark_ambiguity(items: tuple[ConversationSummary, ...]) -> tuple[ConversationSummary, ...]:
    """标记相同可见身份的重复行，不折叠其出现次数和顺序。"""

    identities: dict[tuple[Any, ...], list[str | None]] = {}
    for item in items:
        # 只有重复行都有不同的显式 ID 时，才用 ID 消解相同可见字段。
        fields = (item.ref.contact, item.ref.company, item.ref.job)
        if any(fields):
            identities.setdefault(fields, []).append(item.ref.stable_id)
    ambiguous = {
        fields
        for fields, stable_ids in identities.items()
        if len(stable_ids) > 1
        and (None in stable_ids or len(set(stable_ids)) != len(stable_ids))
    }
    return tuple(
        replace(item, ref=replace(item.ref, identity_ambiguous=True))
        if (item.ref.contact, item.ref.company, item.ref.job) in ambiguous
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
    top_evidence, bottom_evidence = _boundary_evidence(root, rows)
    signature = repr(tuple(
        (
            item.ref.stable_id,
            item.ref.contact,
            item.ref.company,
            item.ref.job,
            item.preview,
            item.timestamp_text,
            item.unread,
            item.unread_count,
            item.kind,
            item.raw_labels,
        )
        for item in items
    )).encode("utf-8")
    return ListPage(
        items=items,
        viewport_id=sha256(signature).hexdigest(),
        viewport=viewport,
        top_evidence=top_evidence,
        bottom_evidence=bottom_evidence,
        top_reached=None if top_evidence is None else top_evidence == "top_visible",
        bottom_reached=None if bottom_evidence is None else bottom_evidence == "bottom_visible",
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
    """选择当前版本实际存在的筛选标签，并核对页面与列表变化。

    真机节点不暴露 selected/checked，因此选中状态只能通过列表内容变化间接判断；
    无法观察变化时仍返回列表，但在 ``status_evidence`` 标注未核实，而不是报成功。
    """

    try:
        enum_mode: ConversationFilterMode | None = ConversationFilterMode(mode)
    except (TypeError, ValueError):
        enum_mode = None
    requested = mode.value if isinstance(mode, ConversationFilterMode) else str(mode).strip()
    page, xml = _read_page(actions, deadline, operation_id)
    _require_messages(actions, page, operation_id)
    if xml is None:
        raise _error(actions, "invalid_page", operation_id, page)
    available = _available_filter_labels(ET.fromstring(xml))
    candidates = _FILTER_LABELS[enum_mode] if enum_mode is not None else (requested,)
    target = next((label for label in candidates if label in available), None)
    if target is None:
        raise _error(actions, "filter_unavailable", operation_id, page)
    points = navigation._tap_points(xml, target)
    if not points:
        raise _error(actions, "target_unavailable", operation_id, page)
    if len(set(points)) > 1:
        raise _error(actions, "target_ambiguous", operation_id, page)
    before = _list_page(page, xml)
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
        raise _error(actions, error.reason, operation_id, page, device_error=error) from error
    try:
        new_page, new_xml = _read_page(actions, deadline, operation_id)
    except BossActionError as error:
        error.page = error.page or page
        error.effect_may_have_occurred = True
        raise
    if new_page.kind != PageKind.MESSAGES:
        raise _error(actions, "navigation_not_confirmed", operation_id, new_page, effect=True)
    if new_xml is None:
        raise _error(actions, "invalid_page", operation_id, new_page, effect=True)
    result = _list_page(new_page, new_xml)
    selected = _selected_filter(ET.fromstring(new_xml))
    confirmed = (
        selected == enum_mode
        if enum_mode is not None
        else target in _available_filter_labels(ET.fromstring(new_xml))
    )
    before_keys = tuple((item.ref.locator, item.preview) for item in before.items)
    after_keys = tuple((item.ref.locator, item.preview) for item in result.items)
    evidence = result.status_evidence
    if confirmed:
        evidence = evidence + ("filter_selected_attribute",)
    elif before_keys != after_keys:
        evidence = evidence + ("filter_list_changed",)
    else:
        evidence = evidence + ("filter_selection_unverified",)
    return replace(
        result,
        filter_mode=enum_mode.value if enum_mode is not None else target,
        status_evidence=evidence,
        page=new_page,
    )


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

    if direction not in {"up", "down"}:
        raise ValueError("direction must be up or down")
    try:
        size = actions.device.get_screen_size(
            timeout_s=_remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
        x = size.width // 2
        top = max(1, int(size.height * 0.25))
        bottom = max(top + 1, int(size.height * 0.75))
        # 内容向下/后续：手指上滑；内容向上/较早：手指下滑。
        y1, y2 = (bottom, top) if direction == "down" else (top, bottom)
        actions.device.swipe(
            x, y1, x, y2, 300,
            timeout_s=_remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
    except DeviceError as error:
        raise _error(actions, error.reason, operation_id, page, device_error=error) from error


def scroll_conversations(
    actions: BossActions,
    direction: str,
    *,
    deadline: float,
    operation_id: str,
) -> ListPage[ConversationSummary]:
    """按内容方向滚动会话列表一次并读取新视口；down 表示浏览下方内容。"""

    if direction not in {"up", "down"}:
        raise ValueError("direction must be up or down")
    page, before_xml = _read_page(actions, deadline, operation_id)
    _require_messages(actions, page, operation_id)
    if before_xml is None:
        raise _error(actions, "invalid_page", operation_id, page)
    before = _list_page(page, before_xml)
    _swipe(actions, page, direction=direction, deadline=deadline, operation_id=operation_id)
    try:
        new_page, xml = _read_page(actions, deadline, operation_id)
    except BossActionError as error:
        error.page = error.page or page
        error.effect_may_have_occurred = True
        raise
    if new_page.kind != PageKind.MESSAGES:
        raise _error(actions, "navigation_not_confirmed", operation_id, new_page, effect=True)
    if xml is None:
        raise _error(actions, "invalid_page", operation_id, new_page, effect=True)
    after = _list_page(new_page, xml)
    overlap, overlap_complete = _conversation_overlap(before.items, after.items)
    changed = before.viewport_id != after.viewport_id
    evidence = after.status_evidence + (
        "scroll_content_changed" if changed else "scroll_no_content_change",
    )
    return replace(
        after,
        changed=changed,
        overlap_refs=overlap,
        overlap_complete=overlap_complete,
        status_evidence=evidence,
    )


def _conversation_overlap(
    before: tuple[ConversationSummary, ...], after: tuple[ConversationSummary, ...]
) -> tuple[tuple[ConversationRef, ...], bool]:
    """返回跨视口唯一可核对的会话身份，并标记身份覆盖是否完整。"""

    def identity(item: ConversationSummary) -> tuple[str, ...] | None:
        if item.ref.stable_id:
            return ("id", item.ref.stable_id)
        fields = (item.ref.contact, item.ref.company, item.ref.job)
        if all(fields):
            return ("fields", *(value for value in fields if value is not None))
        return None

    before_keys = tuple(identity(item) for item in before)
    after_keys = tuple(identity(item) for item in after)
    complete = bool(before_keys and after_keys) and all(
        key is not None
        and before_keys.count(key) == 1
        and after_keys.count(key) == 1
        for key in before_keys + after_keys
    )
    matches = tuple(
        item.ref
        for item, key in zip(before, before_keys)
        if key is not None
        and before_keys.count(key) == 1
        and after_keys.count(key) == 1
    )
    return matches, complete


def _match_ref(summary: ConversationSummary, ref: ConversationRef | str) -> bool:
    """按显式 ID 或可复核字段匹配会话，不用哈希或仅下标定位。"""

    if isinstance(ref, str):
        return ref in {summary.ref.stable_id, summary.ref.contact}
    if ref.stable_id is not None:
        return summary.ref.stable_id == ref.stable_id
    fields = (ref.contact, ref.company, ref.job)
    available = (summary.ref.contact, summary.ref.company, summary.ref.job)
    specified = [(value, actual) for value, actual in zip(fields, available) if value is not None]
    return bool(specified) and all(value == actual for value, actual in specified)


def _message_direction(node: ET.Element) -> MessageDirection:
    """从显式方向属性、左右样式或发送者标签读取消息方向。"""

    descendants = tuple(node.iter())
    bubble = next((child for child in descendants if child.attrib.get("resource-id", "").endswith("/tv_content_text")), None)
    avatar = next((child for child in descendants if child.attrib.get("resource-id", "").endswith("/iv_avatar")), None)
    if bubble is not None and avatar is not None:
        bubble_bounds = _parse_bounds(bubble.attrib.get("bounds"))
        avatar_bounds = _parse_bounds(avatar.attrib.get("bounds"))
        if bubble_bounds and avatar_bounds:
            if avatar_bounds[0] >= bubble_bounds[2]:
                return MessageDirection.OUTBOUND
            if avatar_bounds[2] <= bubble_bounds[0]:
                return MessageDirection.INBOUND
    directions = tuple(child.attrib.get("direction", "").strip().casefold() for child in descendants)
    senders = tuple(
        child.attrib.get(name, "").strip().casefold()
        for child in descendants for name in ("from", "sender")
    )
    marker = " ".join(
        child.attrib.get(name, "") for child in descendants for name in ("resource-id", "class")
    ).casefold()
    if any(any(token in value for token in ("outbound", "outgoing", "sent", "我方")) for value in directions) or any(
        any(token in value for token in ("我方", "我：", "我:", "outbound", "outgoing", "sent"))
        for value in senders
    ) or any(token in marker for token in ("outbound", "outgoing", "sent", "right")):
        return MessageDirection.OUTBOUND
    if any(any(token in value for token in ("inbound", "incoming", "received", "对方")) for value in directions) or any(
        sender in {"hr", "recruiter", "inbound", "incoming", "received", "对方"} for sender in senders
    ) or any(token in marker for token in ("inbound", "incoming", "received", "left")):
        return MessageDirection.INBOUND
    if any("system" in value or "系统" in value for value in directions) or any(
        sender in {"system", "系统"} for sender in senders
    ) or any(token in marker for token in ("system", "系统")):
        return MessageDirection.SYSTEM
    return MessageDirection.UNKNOWN


def _message_type(node: ET.Element, labels: tuple[str, ...]) -> MessageType:
    """从 UI 资源或内容类型识别文本、卡片、图片和语音消息。"""

    if any(child.attrib.get("resource-id", "").endswith("/tv_content_text") for child in node.iter()):
        return MessageType.TEXT
    marker = " ".join(
        child.attrib.get(name, "")
        for child in node.iter() for name in ("type", "resource-id", "class")
    ).casefold()
    accessibility_type = node.attrib.get("content-desc", "").strip().casefold()
    if accessibility_type in {"card", "job card", "职位卡", "职位卡片"} or any(
        token in marker for token in ("card", "职位卡", "job_card")
    ):
        return MessageType.CARD
    if accessibility_type in {"image", "图片", "photo"} or any(
        token in marker for token in ("image", "图片", "photo")
    ):
        return MessageType.IMAGE
    if accessibility_type in {"voice", "语音", "audio"} or any(
        token in marker for token in ("voice", "语音", "audio")
    ):
        return MessageType.VOICE
    if labels:
        return MessageType.TEXT
    return MessageType.UNKNOWN


def _message_nodes(root: ET.Element) -> tuple[ET.Element, ...]:
    """收集聊天气泡或消息容器，保留重复正文的顺序。"""

    recycler = next((node for node in root.iter() if node.attrib.get("resource-id", "").endswith("/mRecycleView")), None)
    if recycler is not None:
        parents = {child: parent for parent in recycler.iter() for child in parent}
        return tuple(parents[node] for node in recycler.iter()
                     if node.attrib.get("resource-id", "").endswith("/tv_content_text")
                     and node.attrib.get("visible-to-user", "true") != "false")
    nodes: list[ET.Element] = []
    for node in root.iter():
        if node.attrib.get("visible-to-user", "true").casefold() == "false":
            continue
        marker = " ".join(
            node.attrib.get(name, "") for name in ("resource-id", "class", "type")
        ).casefold()
        labels = _all_labels(node)
        if node.attrib.get("scrollable", "").casefold() == "true":
            continue
        is_message_type = node.attrib.get("type", "").casefold() in {
            "card", "image", "voice", "audio"
        } or node.attrib.get("content-desc", "").strip().casefold() in {
            "card", "job card", "职位卡", "职位卡片", "image", "图片", "photo", "voice", "语音", "audio"
        }
        if not labels and not is_message_type and not any(
            token in marker for token in ("message_item", "msg_item", "bubble", "job_card", "message_card", "voice", "image")
        ):
            continue
        if is_message_type or any(
            token in marker for token in (
                "message_item", "msg_item", "chat_item", "bubble", "job_card", "message_card", "voice", "image"
            )
        ):
            nodes.append(node)
        elif node.attrib.get("resource-id", "").casefold().endswith(("text", "textview")) and labels:
            nodes.append(node)
    candidates = set(nodes)
    parents = {child: parent for parent in root.iter() for child in parent}
    result: list[ET.Element] = []
    for node in nodes:
        parent = parents.get(node)
        while parent is not None and parent not in candidates:
            parent = parents.get(parent)
        if parent is None:
            result.append(node)
    return tuple(result)


def _message_labels(node: ET.Element) -> tuple[str, ...]:
    """真实文字气泡正文不混入送达状态或头像描述。"""
    bubble = next((child for child in node.iter() if child.attrib.get("resource-id", "").endswith("/tv_content_text")), None)
    return _all_labels(bubble) if bubble is not None else _all_labels(node)


def _view_from_xml(page: PageState, xml: str, ref: ConversationRef | None) -> ConversationView:
    """解析当前聊天 XML，明确这是视口读取而非全历史。"""

    root, _, _ = _tree(xml)
    messages: list[Message] = []
    for order, node in enumerate(_message_nodes(root)):
        labels = _message_labels(node)
        content = "\n".join(labels) if labels else None
        timestamp = _first_time(labels)
        messages.append(
            Message(
                message_id=next((child.get(name) for child in node.iter()
                                 for name in ("message-id", "message_id", "stable-id", "stable_id", "data-id", "data_id")
                                 if child.get(name)), None),
                direction=_message_direction(node),
                type=_message_type(node, labels),
                content=content,
                timestamp_text=timestamp,
                order=order,
                bounds=_first_bounds(node),
            )
        )
    latest: bool | None = None
    for node in root.iter():
        explicit = next((
            node.attrib[name].strip().casefold()
            for name in ("latest-tail-visible", "latest_tail_visible", "at-bottom", "at_bottom")
            if name in node.attrib
        ), None)
        marker = " ".join(
            node.attrib.get(name, "") for name in ("resource-id", "class")
        ).casefold()
        if explicit in {"true", "1", "yes"} or any(
            token in marker for token in ("at_bottom", "bottom_visible")
        ):
            latest = True
            break
        if explicit in {"false", "0", "no"} or any(
            token in marker for token in ("jump_to_bottom", "scroll_to_bottom", "to_latest")
        ):
            latest = False
    missing: list[str] = []
    if not messages:
        missing.append("no_message_nodes_observed")
    if any(message.type == MessageType.UNKNOWN for message in messages):
        missing.append("message_type_unresolved")
    context_payload = "\n".join(
        "\x1f".join((
            str(message.order), message.message_id or "", message.direction.value,
            message.type.value, message.timestamp_text or "", message.content or "",
        ))
        for message in messages
    )
    context_ref = sha256(context_payload.encode("utf-8")).hexdigest() if context_payload else None
    return ConversationView(
        ref=ref,
        messages=tuple(messages),
        read_scope="current_viewport",
        latest_tail_visible=latest,
        history_start_visible=root.get("at-top", "").lower() in {"true", "1"} or any(
            node.get("at-top", "").lower() in {"true", "1"}
            and node.get("resource-id", "").endswith(("/message_list", "/chat_list")) for node in root.iter()
        ),
        missing_or_truncated=tuple(missing),
        context_ref=context_ref or None,
        page=page,
    )


def _header_text(root: ET.Element, tokens: tuple[str, ...]) -> str | None:
    """从聊天页头或职位卡提取字段文本，找不到明确标记时返回 None。"""

    value = _field_by_marker(root, tokens)
    if value is None:
        return None
    cleaned = value.strip().lstrip("@% ").rstrip("@% &")
    return cleaned or None


def _company_from_subtitle(value: str | None) -> str | None:
    """提取“公司 · 角色”的公司部分，纯招聘角色不冒充公司。"""

    if value is None:
        return None
    roles = {"招聘者", "招聘经理", "招聘hr", "hr", "boss", "招聘专员", "猎头", "猎头顾问", "招聘顾问"}
    parts = [part.strip() for part in re.split(r"[·•]", value) if part.strip()]
    companies = [part for part in parts if part.casefold() not in roles]
    return companies[0] if companies else None


def _verify_chat_identity(
    actions: BossActions,
    xml: str,
    ref: ConversationRef,
    page: PageState,
    operation_id: str,
    *, require_all: bool = False,
) -> None:
    """用聊天页明确的会话 ID 或联系人字段核对刚打开的目标。"""

    root, _, _ = _tree(xml)
    header_nodes = tuple(
        node for node in root.iter()
        if any(
            marker in node.attrib.get("resource-id", "").casefold()
            for marker in ("chat_header", "conversation_header", "conversation_title")
        )
    )
    if not header_nodes:
        # 真机聊天页没有上述容器标记，改为在整页中按已知字段 ID 提取。
        header_nodes = (root,)
    observed_id = next(
        (_node_identity(node) for node in header_nodes if _node_identity(node)), None
    )
    if ref.stable_id is not None:
        if observed_id is None:
            raise _error(actions, "identity_unavailable", operation_id, page, effect=True)
        if observed_id != ref.stable_id:
            raise _error(actions, "identity_mismatch", operation_id, page, effect=True)
        return
    observed = {
        "contact": next((
            value for header in header_nodes
            if (value := _header_text(header, ("chat_header_contact", "contact_name",
                                               "boss_name", "tv_title")))
        ), None),
        "company": next((
            _company_from_subtitle(value) for header in header_nodes
            if (value := _header_text(header, ("chat_header_company", "company_name",
                                               "tv_sub_title")))
        ), None),
    }
    if observed["company"] is None:
        # 纯角色副标题没有公司信息；只用明确的职位卡公司字段补齐核验。
        observed["company"] = _header_text(root, ("tv_company_name",))
    expected = {"contact": ref.contact, "company": ref.company}
    compared = 0
    for name, value in expected.items():
        actual = observed[name]
        if require_all and value is not None and value != actual:
            raise _error(actions, "identity_mismatch" if actual else "identity_unavailable", operation_id, page)
        if value is None or actual is None:
            continue
        compared += 1
        if name == "company":
            left, right = value.strip(), actual.strip()
            if left and right and (left == right or left in right or right in left):
                continue
        if value != actual:
            raise _error(actions, "identity_mismatch", operation_id, page, effect=True)
    if compared == 0:
        raise _error(actions, "identity_unavailable", operation_id, page, effect=True)


def _contains_identity(labels: tuple[str, ...], expected: str, *, company: bool = False) -> bool:
    """按详情身份匹配聊天页可见标签，公司简称与全称允许互含。"""

    def normalize(value: str) -> str:
        """折叠身份文本中的大小写和空白差异。"""

        return "".join(value.casefold().split())

    target = normalize(expected)
    return any(
        target in normalize(label) or (company and normalize(label) in target)
        for label in labels if label.strip()
    )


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
        size = actions.device.get_screen_size(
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


def start_conversation(
    actions: BossActions,
    ref: object,
    *,
    deadline: float,
    operation_id: str,
) -> ConversationStartResult:
    """核对职位详情后进入新沟通或已有会话，并再次验证聊天身份。"""

    from . import jobs
    from .jobs import JobRef

    if not isinstance(ref, JobRef):
        raise ValueError("ref must be a JobRef")
    page, xml = _read_page(actions, deadline, operation_id)
    if page.kind != PageKind.JOB_DETAIL or xml is None:
        raise _error(actions, "unsupported_page", operation_id, page)
    page, detail_root, detail_fields = jobs._restore_detail_identity(
        actions, page, ET.fromstring(xml), ref, deadline=deadline, operation_id=operation_id,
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
    if chat_page.kind == PageKind.DIALOG and chat_xml is not None:
        dialog = ET.fromstring(chat_xml)
        dialog_text = " ".join(_all_labels(dialog))
        normalized_dialog = "".join(dialog_text.casefold().split())
        new_job_confirmation = (
            "新职位" in normalized_dialog
            and "继续沟通" in normalized_dialog
            and "温馨提示" in normalized_dialog
        )
        legacy_confirmation = "已沟通过" in dialog_text and "继续沟通" in dialog_text
        if not (new_job_confirmation or legacy_confirmation):
            raise _error(actions, "confirmation_unrecognized", operation_id, chat_page, effect=True)
        confirm = _button_targets(
            dialog, {"继续沟通", "确认", "继续", "沟通新职位"}
        )
        if len(confirm) != 1:
            raise _error(actions, "confirmation_target_ambiguous", operation_id, chat_page, effect=True)
        _tap_node(actions, confirm[0][1], chat_page, deadline, operation_id)
        if new_job_confirmation:
            mode = "new_job_contact"
        chat_page, chat_xml = navigation._read_after_effect(
            actions, deadline=deadline, operation_id=operation_id, previous_page=chat_page,
        )
    if chat_page.kind != PageKind.CHAT or chat_xml is None:
        raise _error(actions, "contact_not_confirmed", operation_id, chat_page, effect=True)

    company = detail_fields.get("company") or ref.company
    expected = ConversationRef(contact=ref.recruiter, company=company, job=ref.title)
    _verify_chat_identity(actions, chat_xml, expected, chat_page, operation_id)
    chat_root = ET.fromstring(chat_xml)
    labels = _all_labels(chat_root)
    if not ref.title or not _contains_identity(labels, ref.title):
        raise _error(actions, "job_identity_unavailable", operation_id, chat_page, effect=True)
    if not company or not _contains_identity(labels, company, company=True):
        raise _error(actions, "company_identity_unavailable", operation_id, chat_page, effect=True)

    header_nodes = tuple(
        node for node in chat_root.iter()
        if any(marker in node.attrib.get("resource-id", "").casefold()
               for marker in ("chat_header", "conversation_header", "conversation_title"))
    )
    contact = next((
        value for header in header_nodes
        if (value := _header_text(header, ("chat_header_contact", "contact_name", "boss_name", "tv_title")))
    ), None)
    chat_company = next((
        _company_from_subtitle(value) for header in header_nodes
        if (value := _header_text(header, ("chat_header_company", "company_name", "tv_sub_title")))
    ), None)
    stable_id = next((
        _node_identity(header) for header in header_nodes if _node_identity(header)
    ), None)
    conversation_ref = ConversationRef(
        stable_id=stable_id,
        contact=contact or ref.recruiter,
        company=chat_company or company,
        job=ref.title,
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
    """用显式hint或已校准BOSS完整提示识别空输入；提示特征歧义不覆盖。"""
    text = field.attrib.get("text", "")
    if not text:
        return ""
    if field.attrib.get("showing-hint-text", "").casefold() == "true":
        return ""
    hint = field.attrib.get("hint") or field.attrib.get("hint-text")
    if hint and text == hint:
        return ""
    if field.attrib.get("resource-id", "").endswith("/editText_with_scrollbar"):
        if text.strip() in {"介绍自己回复率更高哦~", "介绍自己回复率更高哦～", "请输入", "请输入消息", "请输入内容"}:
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


def send_text(
    actions: BossActions,
    ref: ConversationRef,
    text: str,
    *,
    keyboard_package: str,
    resume_verified_draft: bool = False,
    deadline: float,
    operation_id: str,
) -> SendTextResult:
    """核对目标和输入全文后单击一次发送，并独立报告输入法恢复。"""

    if not isinstance(ref, ConversationRef):
        raise ValueError("ref must be a ConversationRef")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text must be a non-empty string")
    page, xml = _read_page(actions, deadline, operation_id)
    if page.kind != PageKind.CHAT or xml is None:
        raise _error(actions, "unsupported_page", operation_id, page)
    _verify_chat_identity(actions, xml, ref, page, operation_id)
    root = ET.fromstring(xml)
    if ref.job and not _contains_identity(_all_labels(root), ref.job):
        raise _error(actions, "identity_mismatch", operation_id, page)
    fields = _edit_fields(root)
    if len(fields) != 1:
        raise _error(actions, "message_input_unavailable", operation_id, page)
    if _input_value(fields[0]) is None:
        return SendTextResult("unknown", "input_placeholder_ambiguous", 0, "not_started", "not_needed", page)
    resume_existing = resume_verified_draft and fields[0].attrib.get('text', '') == text
    if _input_value(fields[0]) and not resume_existing:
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
                _verify_chat_identity(actions, refreshed_xml, ref, refreshed_page, operation_id)
                refreshed_root = ET.fromstring(refreshed_xml)
                refreshed_fields = _edit_fields(refreshed_root)
                if len(refreshed_fields) != 1:
                    raise _error(actions, "message_input_unavailable", operation_id, refreshed_page)
                if _input_value(refreshed_fields[0]) is None:
                    send_status = "unknown"
                    raise _error(actions, "input_placeholder_ambiguous", operation_id, refreshed_page)
                if _input_value(refreshed_fields[0]) and not (resume_existing and refreshed_fields[0].attrib.get('text', '') == text):
                    raise _error(actions, "draft_present", operation_id, refreshed_page)
                field_bounds = _parse_bounds(refreshed_fields[0].attrib.get("bounds"))
                if field_bounds is None:
                    raise _error(actions, "message_input_unavailable", operation_id, refreshed_page)
                if not resume_existing:
                    _tap_node(actions, field_bounds, refreshed_page, send_deadline, operation_id)
                    time.sleep(min(0.8, _remaining(actions, send_deadline, operation_id, refreshed_page)))
                    actions.device.input_text(
                        text, method="adb_keyboard", keyboard_package=keyboard_package,
                        timeout_s=_remaining(actions, send_deadline, operation_id, refreshed_page),
                        parent_operation_id=operation_id,
                    )
                input_page, input_xml = _read_page(actions, send_deadline, operation_id)
                if input_page.kind != PageKind.CHAT or input_xml is None:
                    raise _error(actions, "input_verification_unavailable", operation_id, input_page, effect=True)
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
                        _verify_chat_identity(actions, input_xml, ref, input_page, operation_id)
                        input_root = ET.fromstring(input_xml)
                        input_fields = _edit_fields(input_root)
                if len(input_fields) != 1 or input_fields[0].attrib.get("text", "") != text:
                    raise _error(actions, "input_text_unconfirmed", operation_id, input_page, effect=True)
                send_targets = _button_targets(input_root, {"发送"})
                send_bounds = send_targets[0][1] if len(send_targets) == 1 else _send_resource_bounds(input_root)
                if send_bounds is None:
                    raise _error(actions, "send_control_unavailable", operation_id, input_page)

                # Capture the baseline only after the exact input is visible: IME
                # changes can otherwise expose older matching messages.
                before_view = _view_from_xml(input_page, input_xml, ref)
                _tap_node(actions, send_bounds, input_page, send_deadline, operation_id)
                send_dispatched = True
                while True:
                    result_page, result_xml = _read_page(actions, send_deadline, operation_id)
                    if result_page.kind != PageKind.CHAT or result_xml is None:
                        raise _error(actions, "send_result_unknown", operation_id, result_page, effect=True)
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
                        and text in (message.content or "").splitlines()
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
                            or text not in (old.content or "").splitlines()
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
                        ):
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
                send_status = "unknown" if send_dispatched or error.effect_may_have_occurred or error.reason == "input_placeholder_ambiguous" else "not_performed"
                reason = (
                    "send_pending_unconfirmed"
                    if send_dispatched and delivery_state == "pending" and error.reason == "timeout"
                    else error.reason
                )
            except DeviceError as error:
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
    if len(matches) > 1 or matches[0].ref.identity_ambiguous or (
        isinstance(ref, ConversationRef) and ref.identity_ambiguous
    ):
        raise _error(actions, "target_ambiguous", operation_id, page)
    item = matches[0]
    if item.kind != ConversationKind.HR:
        raise _error(actions, "unsupported_target_kind", operation_id, page)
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
        raise _error(actions, error.reason, operation_id, page, device_error=error) from error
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
    _verify_chat_identity(actions, new_xml, item.ref, new_page, operation_id)
    view = _view_from_xml(new_page, new_xml, item.ref)
    return replace(
        view,
        unread_effect=("may_have_been_consumed" if item.unread is not False else "not_observed_unread"),
    )


def read_conversation(
    actions: BossActions, *, deadline: float, operation_id: str, expected_ref: ConversationRef | None = None
) -> ConversationView:
    """只读取当前聊天视口，保留消息方向、类型、顺序和最新尾部证据。"""

    page, xml = _read_page(actions, deadline, operation_id)
    if page.kind != PageKind.CHAT:
        raise _error(actions, "unsupported_page", operation_id, page)
    if xml is None:
        raise _error(actions, "invalid_page", operation_id, page)
    if expected_ref is not None:
        _verify_chat_identity(actions, xml, expected_ref, page, operation_id, require_all=True)
    return _view_from_xml(page, xml, expected_ref)


def _message_overlap(messages: tuple[Message, ...]) -> tuple[str, ...]:
    """生成不含正文的消息视口重叠指纹，不宣称其为稳定消息 ID。"""

    return tuple(
        sha256("\x1f".join((
            message.message_id or "", message.timestamp_text or "",
            message.direction.value, message.type.value, message.content or "",
        )).encode("utf-8")).hexdigest()
        for message in messages
    )


def scroll_conversation(
    actions: BossActions,
    direction: str,
    *,
    deadline: float,
    operation_id: str,
    expected_ref: ConversationRef | None = None,
) -> ConversationView:
    """按内容方向滚动聊天视口一次；down 浏览后续内容并保留重叠核对依据。"""

    if direction not in {"up", "down"}:
        raise ValueError("direction must be up or down")
    page, xml = _read_page(actions, deadline, operation_id)
    if page.kind != PageKind.CHAT:
        raise _error(actions, "unsupported_page", operation_id, page)
    if xml is None:
        raise _error(actions, "invalid_page", operation_id, page)
    if expected_ref is not None:
        _verify_chat_identity(actions, xml, expected_ref, page, operation_id, require_all=True)
    before = _view_from_xml(page, xml, expected_ref)
    _swipe(actions, page, direction=direction, deadline=deadline, operation_id=operation_id)
    try:
        new_page, new_xml = _read_page(actions, deadline, operation_id)
    except BossActionError as error:
        error.page = error.page or page
        error.effect_may_have_occurred = True
        raise
    if new_page.kind != PageKind.CHAT:
        raise _error(actions, "navigation_not_confirmed", operation_id, new_page, effect=True)
    if new_xml is None:
        raise _error(actions, "invalid_page", operation_id, new_page, effect=True)
    if expected_ref is not None:
        _verify_chat_identity(actions, new_xml, expected_ref, new_page, operation_id, require_all=True)
    after = _view_from_xml(new_page, new_xml, expected_ref)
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
