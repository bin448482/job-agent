"""解析聊天视口消息、核验聊天身份并打开、读取或滚动会话。"""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from dataclasses import replace
from hashlib import sha256
from typing import TYPE_CHECKING

from actions.device.interface import DeviceError

from .._xml import (
    _all_labels, _field_by_marker, _parse_bounds, _resource_suffix, _tree,
)
from ..types import (
    BossActionError, ListPage, PageKind, PageState, validate_swipe_direction,
)
from .identity import matches_conversation_ref
from .list_parser import _first_time
from .models import (
    ConversationKind, ConversationRef, ConversationSummary, ConversationView,
    Message, MessageDirection, MessageType,
)
from .runtime import (
    _error, _read_list_snapshot, _read_page, _remaining, _swipe,
)

if TYPE_CHECKING:
    from ..actions import BossActions


def _first_bounds(element: ET.Element) -> tuple[int, int, int, int] | None:
    """返回行或其第一个带边界后代的可点击区域。"""

    for node in element.iter():
        bounds = _parse_bounds(node.attrib.get("bounds"))
        if bounds is not None:
            return bounds
    return None


def _message_direction(node: ET.Element) -> MessageDirection:
    """从显式方向属性、左右样式或发送者标签读取消息方向。"""

    descendants = tuple(node.iter())
    bubble = next((child for child in descendants if child.attrib.get("resource-id", "").endswith("/tv_content_text")), None)
    if bubble is None:
        bubble = next((child for child in descendants if _resource_suffix(child) == "ll_card_view"), None)
    if _resource_suffix(node) == "tv_text":
        return MessageDirection.SYSTEM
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


_CARD_CONTAINER_MARKERS = (
    "card", "职位卡", "job_card", "jobcard", "job_detail", "jobdetail",
    "pk_card", "pkcard", "competitor", "contact_card", "contactcard",
    "name_card", "namecard", "detail_card", "detailcard", "名片",
)
_NON_TEXT_NODE_MARKERS = (
    "image", "图片", "photo", "voice", "语音", "audio",
)
_METADATA_TEXT_PATTERNS = (
    re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?$"),
    re.compile(r"^\d{1,2}[-/.]\d{1,2}\s+\d{1,2}:\d{2}$"),
    re.compile(r"^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}(?:\s+\d{1,2}:\d{2})?$"),
    re.compile(r"^\d{4}年\d{1,2}月\d{1,2}日(?:\s*\d{1,2}:\d{2})?$"),
    re.compile(r"^\d{1,2}月\d{1,2}日(?:\s*\d{1,2}:\d{2})?$"),
    re.compile(
        r"^(?:今天|昨天|前天|星期[一二三四五六日天]|周[一二三四五六日天])"
        r"\s*\d{1,2}:\d{2}$"
    ),
)
_METADATA_STATUS_TEXTS = frozenset({
    "送达", "已送达", "已读", "未读", "已发送", "发送中", "发送失败",
    "撤回", "已撤回", "delivered", "read", "sent", "sending", "failed",
})
# 仅明确已送达/已读的状态才算送达证据；请求中/失败/无状态/草稿都不算。
_DELIVERED_STATUS_TEXTS = frozenset({
    "送达", "已送达", "已读", "对方已读", "已读回执", "delivered", "read",
})
_PENDING_STATUS_TOKENS = ("发送中", "正在发送", "sending", "pending", "uploading", "上传中")
_FAILED_STATUS_TOKENS = (
    "发送失败", "发送未成功", "消息发送失败", "未送达", "failed", "retry",
)


def _status_text_state(text: str | None) -> str | None:
    """把状态标签归一为 delivered/pending/failed；其它文案不猜测。"""

    if not isinstance(text, str):
        return None
    normalized = " ".join(text.split()).strip()
    normalized = normalized.strip("[]【】()（）").strip()
    if not normalized:
        return None
    folded = normalized.casefold()
    compact = "".join(folded.split())
    if compact in _DELIVERED_STATUS_TEXTS:
        return "delivered"
    if any("".join(token.casefold().split()) in compact for token in _FAILED_STATUS_TOKENS):
        return "failed"
    if any("".join(token.casefold().split()) in compact for token in _PENDING_STATUS_TOKENS):
        return "pending"
    return None


def _is_system_metadata_text(text: str | None) -> bool:
    """判断纯文本是否仅为日期/时间/送达状态等非业务元数据节点。"""

    if not isinstance(text, str):
        return False
    normalized = " ".join(text.split()).strip()
    stripped = normalized.strip("[]【】()（）").strip()
    if not normalized:
        return False
    if normalized.casefold() in _METADATA_STATUS_TEXTS:
        return True
    if stripped.casefold() in _METADATA_STATUS_TEXTS:
        return True
    return any(pattern.fullmatch(normalized) for pattern in _METADATA_TEXT_PATTERNS)


def _status_only_row_state(node: ET.Element) -> str | None:
    """识别仅承载送达/发送中等状态的独立元数据行，不作为消息参与差分。"""

    descendants = tuple(node.iter())
    if any(
        _resource_suffix(child) in {"tv_content_text", "ll_card_view"}
        for child in descendants
    ):
        return None
    marker = " ".join(
        child.attrib.get(name, "")
        for child in descendants
        for name in ("type", "resource-id", "class", "content-desc")
    ).casefold()
    if any(token in marker for token in _CARD_CONTAINER_MARKERS + _NON_TEXT_NODE_MARKERS):
        return None
    labels = _all_labels(node)
    if not labels:
        return None
    if not all(
        _is_system_metadata_text(label) or _status_text_state(label) is not None
        for label in labels
    ):
        return None
    status: str | None = None
    for child in descendants:
        for name in ("text", "content-desc", "content_description", "status", "state"):
            state = _status_text_state(child.attrib.get(name))
            if state is not None:
                status = _merge_delivery_status(status, state)
    return status


def _message_type(node: ET.Element, labels: tuple[str, ...]) -> MessageType:
    """从 UI 资源或内容类型识别文本、卡片、图片和语音消息。

    卡片容器内也可能使用 ``tv_content_text`` 承载标题/正文；先按卡片资源与
    语义标记归类，避免本系统顶部动作产生的出站卡片被误当作人工文本气泡。
    """

    marker = " ".join(
        child.attrib.get(name, "")
        for child in node.iter() for name in ("type", "resource-id", "class")
    ).casefold()
    accessibility_type = node.attrib.get("content-desc", "").strip().casefold()
    if accessibility_type in {"card", "job card", "职位卡", "职位卡片"} or any(
        token in marker for token in _CARD_CONTAINER_MARKERS
    ):
        return MessageType.CARD
    if any(child.attrib.get("resource-id", "").endswith("/tv_content_text") for child in node.iter()):
        return MessageType.TEXT
    if accessibility_type in {"image", "图片", "photo"} or any(
        token in marker for token in _NON_TEXT_NODE_MARKERS[:3]
    ):
        return MessageType.IMAGE
    if accessibility_type in {"voice", "语音", "audio"} or any(
        token in marker for token in _NON_TEXT_NODE_MARKERS[3:]
    ):
        return MessageType.VOICE
    if labels:
        return MessageType.TEXT
    return MessageType.UNKNOWN


def _message_recycler(root: ET.Element) -> ET.Element | None:
    """定位聊天消息可滚动容器；优先 mRecycleView，否则取唯一 RecyclerView。"""

    recycler = next(
        (node for node in root.iter()
         if node.attrib.get("resource-id", "").endswith("/mRecycleView")),
        None,
    )
    if recycler is not None:
        return recycler
    candidates = [
        node for node in root.iter()
        if node.attrib.get("scrollable", "").casefold() == "true"
        and "recyclerview" in node.attrib.get("class", "").casefold()
    ]
    return candidates[0] if len(candidates) == 1 else None


def _message_nodes(root: ET.Element) -> tuple[ET.Element, ...]:
    """收集聊天气泡、消息行与非消息卡片/图片等上下文容器，保留顺序。"""

    recycler = _message_recycler(root)
    if recycler is not None:
        nodes = []
        for row in recycler:
            if row.get("visible-to-user", "true") == "false":
                continue
            if _status_only_row_state(row) is not None:
                continue
            descendants = tuple(row.iter())
            fields = {_resource_suffix(child) for child in descendants}
            marker = " ".join(
                child.attrib.get(name, "")
                for child in descendants for name in ("type", "resource-id", "class", "content-desc")
            ).casefold()
            if "tv_content_text" in fields or "ll_card_view" in fields:
                nodes.append(row)
            elif fields <= {"", "tv_text"}:
                nodes.extend(child for child in row.iter() if _resource_suffix(child) == "tv_text"
                             and child.get("text", "").strip() and not _first_time((child.get("text", ""),)))
            elif any(token in marker for token in _CARD_CONTAINER_MARKERS + _NON_TEXT_NODE_MARKERS):
                nodes.append(row)
            elif _all_labels(row) and _message_direction(row) != MessageDirection.UNKNOWN:
                nodes.append(row)
        return tuple(nodes)
    nodes: list[ET.Element] = []
    for node in root.iter():
        if node.attrib.get("visible-to-user", "true").casefold() == "false":
            continue
        if _status_only_row_state(node) is not None:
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


def _viewport_bounds(root: ET.Element) -> tuple[int, int, int, int] | None:
    """由消息流 RecyclerView 与根节点交集推导聊天手势落点区域边界。"""

    root_bounds = _parse_bounds(root.attrib.get("bounds"))
    recycler = _message_recycler(root)
    recycler_bounds = (
        _parse_bounds(recycler.attrib.get("bounds"))
        if recycler is not None else None
    )
    if root_bounds is not None and recycler_bounds is not None:
        left, top = max(root_bounds[0], recycler_bounds[0]), max(root_bounds[1], recycler_bounds[1])
        right, bottom = min(root_bounds[2], recycler_bounds[2]), min(root_bounds[3], recycler_bounds[3])
        if left >= right or top >= bottom:
            return None
        return (left, top, right, bottom)
    return root_bounds if root_bounds is not None else recycler_bounds


def _bubble_node(node: ET.Element) -> ET.Element | None:
    """返回消息行内承载人工正文的文字气泡节点。"""

    return next(
        (child for child in node.iter()
         if child.attrib.get("resource-id", "").endswith("/tv_content_text")),
        None,
    )


def _message_labels(node: ET.Element) -> tuple[str, ...]:
    """真实文字气泡正文不混入送达状态或头像描述。"""
    bubble = _bubble_node(node)
    return _all_labels(bubble) if bubble is not None else _all_labels(node)


def _merge_delivery_status(current: str | None, extra: str | None) -> str | None:
    """合并同一消息可见的多处状态；失败优先于发送中，冲突不升级为已送达。"""

    if extra is None:
        return current
    if current is None:
        return extra
    if current == extra:
        return current
    if "failed" in {current, extra}:
        return "failed"
    if "pending" in {current, extra}:
        return "pending"
    return None


def _node_delivery_status(
    node: ET.Element, bubble: ET.Element | None, *, metadata_text: bool,
) -> str | None:
    """读取消息行内气泡之外的明确送达/已读或发送中/失败状态。"""

    excluded: set[ET.Element] = set()
    if bubble is not None:
        excluded.update(bubble.iter())

        def mark_branch(current: ET.Element) -> bool:
            """标记包含正文气泡的祖先节点，避免聚合描述混入状态判断。"""

            if current is bubble:
                return True
            for child in current:
                if mark_branch(child):
                    excluded.add(current)
                    return True
            return False

        mark_branch(node)
    status: str | None = None
    for child in node.iter():
        if child in excluded:
            continue
        if child.attrib.get("visible-to-user", "true").casefold() == "false":
            continue
        if bubble is None and not metadata_text:
            # 没有正文气泡结构时，只认明确状态控件标记，避免把普通正文词当状态。
            marker = " ".join(
                child.attrib.get(name, "") for name in ("resource-id", "class")
            ).casefold()
            if not any(token in marker for token in (
                "tv_status", "msg_status", "delivery", "read_status", "tv_state",
            )):
                continue
        values = [
            child.attrib.get(name, "")
            for name in ("text", "content-desc", "content_description", "status", "state")
        ]
        for value in values:
            state = _status_text_state(value)
            if state is not None:
                status = _merge_delivery_status(status, state)
                break
    return status


def _attach_adjacent_delivery_status(
    root: ET.Element, nodes: tuple[ET.Element, ...], messages: list[Message],
) -> None:
    """把紧邻出站文本的独立状态行附着到该出站，不增加消息或跨卡片/入站附着。"""

    node_index = {id(node): index for index, node in enumerate(nodes)}

    def attach(index: int, state: str | None) -> None:
        """将独立状态合并到指定消息的 delivery_status。"""

        if state is None:
            return
        target = messages[index]
        messages[index] = replace(
            target,
            delivery_status=_merge_delivery_status(target.delivery_status, state),
        )

    def note_business(index: int, last_outbound: int | None) -> int | None:
        """按业务消息类型更新可接收后续独立状态的最近出站文本。"""

        message = messages[index]
        is_outbound_text = (
            message.direction == MessageDirection.OUTBOUND
            and message.type == MessageType.TEXT
            and bool(message.content)
        )
        if is_outbound_text:
            return index
        if message.direction == MessageDirection.SYSTEM:
            return last_outbound
        return None

    recycler = _message_recycler(root)
    last_outbound: int | None = None
    if recycler is not None:
        for row in recycler:
            if row.attrib.get("visible-to-user", "true").casefold() == "false":
                continue
            index = node_index.get(id(row))
            if index is not None:
                last_outbound = note_business(index, last_outbound)
                message = messages[index]
                if (message.direction == MessageDirection.SYSTEM
                        and message.delivery_status is not None
                        and _is_system_metadata_text(message.content)
                        and last_outbound is not None):
                    attach(last_outbound, message.delivery_status)
                continue
            state = _status_only_row_state(row)
            if state is not None and last_outbound is not None:
                attach(last_outbound, state)
        return

    excluded_descendants = {
        id(child) for node in nodes for child in node.iter() if child is not node
    }
    for element in root.iter():
        if id(element) in excluded_descendants:
            continue
        if element.attrib.get("visible-to-user", "true").casefold() == "false":
            continue
        index = node_index.get(id(element))
        if index is not None:
            last_outbound = note_business(index, last_outbound)
            message = messages[index]
            if (message.direction == MessageDirection.SYSTEM
                    and message.delivery_status is not None
                    and _is_system_metadata_text(message.content)
                    and last_outbound is not None):
                attach(last_outbound, message.delivery_status)
            continue
        state = _status_only_row_state(element)
        if state is not None:
            if last_outbound is not None:
                attach(last_outbound, state)
            for child in element.iter():
                if child is not element:
                    excluded_descendants.add(id(child))


def _view_from_xml(page: PageState, xml: str, ref: ConversationRef | None) -> ConversationView:
    """解析当前聊天 XML，明确这是视口读取而非全历史。"""

    root, _, _ = _tree(xml)
    nodes = _message_nodes(root)
    messages: list[Message] = []
    for order, node in enumerate(nodes):
        labels = _message_labels(node)
        content = "\n".join(labels) if labels else None
        timestamp = _first_time(labels)
        direction = _message_direction(node)
        message_type = _message_type(node, labels)
        bubble = _bubble_node(node)
        has_bubble = bubble is not None
        delivery_status = _node_delivery_status(
            node, bubble if has_bubble else None,
            metadata_text=_is_system_metadata_text(content),
        )
        if (
            message_type == MessageType.TEXT
            and _is_system_metadata_text(content)
            and (
                direction == MessageDirection.UNKNOWN
                or (not has_bubble and direction == MessageDirection.OUTBOUND)
                or (not has_bubble and direction == MessageDirection.INBOUND)
            )
        ):
            direction = MessageDirection.SYSTEM
        messages.append(
            Message(
                message_id=next((child.get(name) for child in node.iter()
                                 for name in ("message-id", "message_id", "stable-id", "stable_id", "data-id", "data_id")
                                 if child.get(name)), None),
                direction=direction,
                type=message_type,
                content=content,
                timestamp_text=timestamp,
                order=order,
                bounds=_first_bounds(node),
                delivery_status=delivery_status,
            )
        )
    _attach_adjacent_delivery_status(root, nodes, messages)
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
        ui_xml=xml,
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
    roles = {
        "招聘者", "招聘经理", "招聘hr", "hr", "boss", "招聘专员", "猎头",
        "猎头顾问", "招聘顾问", "人才经纪人", "代理机构",
    }
    parts = [part.strip() for part in re.split(r"[·•]", value) if part.strip()]
    companies = [part for part in parts if part.casefold() not in roles]
    return companies[0] if companies else None


_AGENCY_ROLE_MARKERS = ("猎头", "人才经纪人", "代理机构")


def _is_agency_subtitle(value: str | None) -> bool:
    """判断聊天副标题是否为代理/猎头角色；此时职位卡公司是客户而非会话公司。"""

    return bool(value) and any(marker in value for marker in _AGENCY_ROLE_MARKERS)


def _verify_chat_identity(
    actions: BossActions,
    xml: str,
    ref: ConversationRef,
    page: PageState,
    operation_id: str,
    *, require_all: bool = False,
) -> None:
    """用聊天头的联系人与可见公司核对目标；列表预览哈希不冒充聊天页 ID。"""

    root, _, _ = _tree(xml)
    header_nodes = tuple(
        node for node in root.iter()
        if any(
            marker in node.attrib.get("resource-id", "").casefold()
            for marker in ("chat_header", "conversation_header", "conversation_title", "cl_title")
        )
    )
    if not header_nodes:
        # 真机聊天页没有上述容器标记，改为在整页中按已知字段 ID 提取。
        header_nodes = (root,)
    subtitle = next((
        value for header in header_nodes
        if (value := _header_text(header, ("chat_header_company", "company_name",
                                           "tv_sub_title")))
    ), None)
    observed = {
        "contact": next((
            value for header in header_nodes
            if (value := _header_text(header, ("chat_header_contact", "contact_name",
                                               "boss_name", "tv_title")))
        ), None),
        "company": _company_from_subtitle(subtitle),
    }
    if observed["company"] is None and not _is_agency_subtitle(subtitle):
        # 纯角色副标题没有公司信息；直接雇主才用明确的职位卡公司字段补齐核验。
        # 猎头/人才经纪人/代理机构的职位卡公司是客户，不能当成会话公司比对。
        observed["company"] = _header_text(root, ("tv_company_name",))
    expected = {"contact": ref.contact, "company": ref.company}
    compared = 0
    for name, value in expected.items():
        actual = observed[name]
        if value is None:
            continue
        if actual is None:
            # 真实聊天头可能只显示联系人而不显示公司；联系人缺失仍按严格
            # require_all 拒绝，公司缺失允许用已核验联系人生效。
            if require_all and name == "contact":
                raise _error(actions, "identity_unavailable", operation_id, page)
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


# 点击打开会话后最多核验两次页面：先等约 1.0 秒读一次，未变化再等约 1.5 秒读一次。
_OPEN_CONFIRM_WAITS = (1.0, 1.5)


def _reusable_listing(
    actions: BossActions,
    listing: ListPage[ConversationSummary] | None,
    *,
    deadline: float,
    operation_id: str,
) -> ListPage[ConversationSummary]:
    """用传入列表前做一次前台新鲜度核对；不通过时回退完整读取。

    通过条件：``listing.page`` 为消息列表，且当前前台仍是 BOSS 包、Activity 与
    ``listing.page.activity`` 完全一致。核对只读一次前台，不重读整页、不截图；
    未通过或未传入时回退既有完整读取。
    """

    if listing is not None and listing.page is not None and listing.page.kind == PageKind.MESSAGES:
        try:
            foreground = actions.device.get_foreground_app(
                timeout_s=_remaining(actions, deadline, operation_id, listing.page),
                parent_operation_id=operation_id,
            )
        except DeviceError as error:
            raise _error(actions, error.reason, operation_id, listing.page, device_error=error) from error
        if foreground.package == actions.boss_package and foreground.activity == listing.page.activity:
            return listing
    return _read_list_snapshot(actions, deadline, operation_id)


def _read_after_open_effect(
    actions: BossActions,
    *,
    deadline: float,
    operation_id: str,
    previous_page: PageState,
) -> tuple[PageState, str | None]:
    """点击打开会话后有界核对：最多读两次页面，页面变化立即返回。

    第一次等待约 1.0 秒后读页；若页面未变化，再等待约 1.5 秒读第二次。两次仍未
    变化时返回最后一次读到的页面，交由调用方走既有“未确认跳转”错误路径。读取或
    超时错误保留点击可能已发生的副作用；错误码与既有行为一致。
    """

    page: PageState = previous_page
    xml: str | None = None
    for wait in _OPEN_CONFIRM_WAITS:
        try:
            remaining = _remaining(actions, deadline, operation_id, previous_page)
            time.sleep(min(wait, remaining))
            page, xml = _read_page(actions, deadline, operation_id)
        except BossActionError as error:
            error.page = error.page or previous_page
            error.effect_may_have_occurred = True
            raise
        if page != previous_page:
            return page, xml
    return page, xml


def open_conversation(
    actions: BossActions,
    ref: ConversationRef | str,
    *,
    deadline: float,
    operation_id: str,
    listing: ListPage[ConversationSummary] | None = None,
) -> ConversationView:
    """从当前列表按身份重定位并打开会话，记录未读角标可能被消耗。

    可传入刚读取的 ``listing``：只做一次前台新鲜度核对（包名、Activity 与页面类型
    仍与 ``listing.page`` 一致且为消息列表）后直接用其行身份与 bounds 定位并点击，
    不再整页读取/截图；核对不通过则回退现有完整读取。点击后最多读两次页面核验跳转；
    两次均仍为原消息列表时，重新读取并唯一重定位目标行后最多再点一次。页面变化、
    弹窗或不确定结果不重试；点击后的身份核验合同不变。
    """

    if not isinstance(ref, (ConversationRef, str)):
        raise ValueError("ref must be ConversationRef or str")
    listing = _reusable_listing(actions, listing, deadline=deadline, operation_id=operation_id)
    page = listing.page
    assert page is not None

    def resolve_target(
        items: tuple[ConversationSummary, ...], current_page: PageState,
    ) -> ConversationSummary:
        """按身份唯一重定位目标行，按既有优先级拒绝缺失、歧义或非 HR 目标。"""

        matches = [candidate for candidate in items if matches_conversation_ref(candidate, ref)]
        if not matches:
            raise _error(actions, "target_unavailable", operation_id, current_page)
        if len(matches) > 1 or matches[0].ref.identity_ambiguous or (
            isinstance(ref, ConversationRef) and ref.identity_ambiguous
        ):
            raise _error(actions, "target_ambiguous", operation_id, current_page)
        target = matches[0]
        if target.kind != ConversationKind.HR:
            raise _error(actions, "unsupported_target_kind", operation_id, current_page)
        return target

    item = resolve_target(listing.items, page)

    def tap_item(target: ConversationSummary, current_page: PageState) -> None:
        """核对目标行点击区域并执行一次设备点击。"""

        if target.bounds is None:
            raise _error(actions, "target_unavailable", operation_id, current_page)
        point = (
            (target.bounds[0] + target.bounds[2]) // 2,
            (target.bounds[1] + target.bounds[3]) // 2,
        )
        try:
            size = actions.device.get_screen_size(
                timeout_s=_remaining(actions, deadline, operation_id, current_page),
                parent_operation_id=operation_id,
            )
            if not (0 <= point[0] < size.width and 0 <= point[1] < size.height):
                raise _error(actions, "target_out_of_bounds", operation_id, current_page)
            actions.device.tap(
                point[0], point[1],
                timeout_s=_remaining(actions, deadline, operation_id, current_page),
                parent_operation_id=operation_id,
            )
        except DeviceError as error:
            raise _error(
                actions, error.reason, operation_id, current_page, device_error=error,
            ) from error

    tap_item(item, page)
    new_page, new_xml = _read_after_open_effect(
        actions, deadline=deadline, operation_id=operation_id, previous_page=page,
    )
    if new_page.kind == PageKind.MESSAGES and new_page.activity == page.activity:
        # 仅在两次点击后读页都仍是原列表时，才刷新行位置并尝试一次补点。
        try:
            refreshed = _read_list_snapshot(actions, deadline, operation_id)
        except BossActionError as error:
            error.effect_may_have_occurred = True
            raise
        refreshed_page = refreshed.page
        assert refreshed_page is not None
        if refreshed_page.activity == page.activity:
            item = resolve_target(refreshed.items, refreshed_page)
            tap_item(item, refreshed_page)
            page = refreshed_page
            new_page, new_xml = _read_after_open_effect(
                actions, deadline=deadline, operation_id=operation_id, previous_page=page,
            )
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


def scroll_conversation(
    actions: BossActions,
    direction: str,
    *,
    deadline: float,
    operation_id: str,
    expected_ref: ConversationRef | None = None,
) -> ConversationView:
    """按内容方向滚动聊天视口一次，手势限制在当前消息视口内。

    滚动前后均核对聊天身份；手势落点区域取自当前聊天 XML 的消息视口，
    避免进入输入法键盘区域，无边界或覆盖全屏时保持全屏 25%–75% 算法，
    默认手势时长 300 毫秒。页面跳转、身份不符或读取失败按既有错误合同
    停止，不重试。
    """

    validate_swipe_direction(direction)
    page, xml = _read_page(actions, deadline, operation_id)
    if page.kind != PageKind.CHAT:
        raise _error(actions, "unsupported_page", operation_id, page)
    if xml is None:
        raise _error(actions, "invalid_page", operation_id, page)
    if expected_ref is not None:
        _verify_chat_identity(actions, xml, expected_ref, page, operation_id, require_all=True)
    root, _, _ = _tree(xml)
    _swipe(
        actions, page, direction=direction, deadline=deadline,
        operation_id=operation_id, gesture_bounds=_viewport_bounds(root),
    )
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
        _verify_chat_identity(
            actions, new_xml, expected_ref, new_page, operation_id, require_all=True,
        )
    return _view_from_xml(new_page, new_xml, expected_ref)
