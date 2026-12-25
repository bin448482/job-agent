"""提供 BOSS 动作共用的只读 XML 解析、标签和会话行结构 helper。"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass


@dataclass(frozen=True)
class _Node:
    """保存解析 XML 节点所需的非正文结构。"""

    element: ET.Element
    labels: tuple[str, ...]
    bounds: tuple[int, int, int, int] | None
    parent: ET.Element | None


# 真机 2026-12-05 观察到消息列表顶部为“全部/新招呼/仅沟通/有交换”，
# 且节点不暴露 selected/checked，选中状态只能靠列表内容变化间接判断。
_SYSTEM_MARKERS = ("发布了新职位", "新职位", "系统通知", "系统消息", "system", "new job")
# 会话列表行中承载聊天预览/正文的资源字段；系统标记只据结构化标题/行类型，
# 不据这些字段，避免 HR 预览里的普通词（如 System design）误判为系统通知。
_SYSTEM_PREVIEW_FIELDS = frozenset({
    "tv_msg", "tv_content_text", "tv_content", "tv_message", "tv_last_msg", "message_text",
})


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


def _visible(node: ET.Element) -> bool:
    """判断节点当前对用户可见且启用。"""

    return (
        node.attrib.get("visible-to-user", "true").casefold() != "false"
        and node.attrib.get("enabled", "true").casefold() != "false"
    )


def _row_bounds(
    row: ET.Element,
    viewport_bounds: tuple[int, int, int, int] | None,
) -> tuple[int, int, int, int] | None:
    """推导代表整行的可点击区域，供摘要、完整性与打开会话点击共用。

    优先采用行容器自身 bounds。容器缺少 bounds，或自身 bounds 只覆盖行内
    窄控件（如姓名文本 `[228,955][371,1014]`）时，改用子树纵向范围构造
    整行区域：横向在已知列表视口时取视口左右边界，否则取子树最宽左右边界。
    这样点击点落在 BOSS 视为“打开会话”的行中心，而不是窄文本区域。
    """

    direct = _parse_bounds(row.attrib.get("bounds"))
    descendant_bounds = [
        bounds
        for node in row.iter()
        if node.attrib.get("visible-to-user", "true").casefold() != "false"
        and (bounds := _parse_bounds(node.attrib.get("bounds"))) is not None
    ]
    if direct is not None and (
        viewport_bounds is None
        or direct[2] - direct[0] >= viewport_bounds[2] - viewport_bounds[0]
    ):
        return direct
    if not descendant_bounds:
        return direct
    top = min(bounds[1] for bounds in descendant_bounds)
    bottom = max(bounds[3] for bounds in descendant_bounds)
    if viewport_bounds is not None:
        left, right = viewport_bounds[0], viewport_bounds[2]
    else:
        left = min(bounds[0] for bounds in descendant_bounds)
        right = max(bounds[2] for bounds in descendant_bounds)
    return (left, top, right, bottom)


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


def _resource_suffix(node: ET.Element) -> str:
    """返回 XML resource-id 的短名称，供行结构校验使用。"""

    return node.attrib.get("resource-id", "").rsplit("/", 1)[-1].casefold()


def _system_marker_labels(element: ET.Element) -> tuple[str, ...]:
    """收集非聊天预览、非容器汇总的可见标题标签，供系统卡片标记判定。"""

    labels: list[str] = []
    for node in element.iter():
        if node.attrib.get("visible-to-user", "true").casefold() == "false":
            continue
        # 有子节点的容器可能通过 content-desc 汇总整行文本，不能当作标题证据。
        if len(node):
            continue
        if _resource_suffix(node) in _SYSTEM_PREVIEW_FIELDS:
            continue
        labels.extend(
            value
            for name in ("text", "content-desc", "content_description")
            if (value := node.attrib.get(name, "").strip())
        )
    return tuple(labels)


def _has_system_marker(labels: tuple[str, ...]) -> bool:
    """判断暴露标题标签是否含系统标记；英文标记按词边界匹配，中文按子串。"""

    for label in labels:
        folded = label.casefold()
        for marker in _SYSTEM_MARKERS:
            marker_folded = marker.casefold()
            if marker_folded.isascii():
                pattern = r"(?<![a-z0-9])" + r"\s+".join(
                    re.escape(part) for part in marker_folded.split()
                ) + r"(?![a-z0-9])"
                if re.search(pattern, folded):
                    return True
            elif marker_folded in folded:
                return True
    return False


def _row_candidates(root: ET.Element, parents: dict[ET.Element, ET.Element]) -> tuple[ET.Element, ...]:
    """只从唯一 RecyclerView 内提取真实行，并压平重复的父子容器。"""

    list_nodes = [
        node for node in root.iter()
        if node.attrib.get("class", "").rsplit(".", 1)[-1] == "RecyclerView"
        or _resource_suffix(node) == "recyclerview"
    ]
    if len(list_nodes) != 1:
        return ()
    listing = list_nodes[0]
    candidates: list[ET.Element] = []

    def visit(container: ET.Element) -> None:
        """收集有且仅有一个姓名字段的顶层行容器。"""

        for child in list(container):
            if child.attrib.get("visible-to-user", "true").casefold() == "false":
                continue
            names = [node for node in child.iter() if _resource_suffix(node) == "tv_name"]
            system_row = _has_system_marker(_system_marker_labels(child))
            row_resource = any(
                token in _resource_suffix(child)
                for token in ("conversation_row", "message_item", "chat_item", "msg_item", "row", "item")
            )
            if (len(names) == 1 or (not names and system_row)) and (
                row_resource or child.attrib.get("clickable", "").casefold() == "true"
            ):
                candidates.append(child)
            else:
                visit(child)

    visit(listing)
    # 若 XML 在行下重复暴露可点击父/子容器，仅保留最外层真实行。
    selected: list[ET.Element] = []
    for node in candidates:
        ancestor = parents.get(node)
        while ancestor is not None and ancestor is not listing:
            if ancestor in candidates:
                break
            ancestor = parents.get(ancestor)
        else:
            selected.append(node)
    return tuple(selected)
