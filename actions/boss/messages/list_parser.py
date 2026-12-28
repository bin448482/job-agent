"""解析会话列表 XML/截图并生成会话摘要与列表页证据。"""

from __future__ import annotations

import re
import struct
import xml.etree.ElementTree as ET
import zlib
from dataclasses import replace
from hashlib import sha256

from .._xml import (
    _all_labels, _field_by_marker, _has_system_marker, _parse_bounds,
    _resource_suffix, _row_bounds, _row_candidates, _system_marker_labels,
    _tree,
)
from ..types import ListPage, PageKind, PageState
from .identity import conversation_identity
from .models import (
    ConversationFilterMode, ConversationKind, ConversationRef, ConversationSummary,
)
from .png import _PngFrame, _decode_png, _red_pixels


_TIME_RE = re.compile(
    r"(?:\d{1,2}:\d{2}|昨天|前天|今天|刚刚|(?:星期|周)[一二三四五六日天]|"
    r"\d{1,2}月\d{1,2}日|\d{4}[-/]\d{1,2}[-/]\d{1,2})"
)


_COUNT_RE = re.compile(r"^\s*(\d{1,4})\s*$")


def _filter_active(root: ET.Element) -> bool | None:
    """从唯一的列表过滤控件判断当前是否存在已应用筛选。"""

    controls = [
        node for node in root.iter()
        if node.attrib.get("resource-id", "").rsplit("/", 1)[-1] == "tv_filter"
        and node.attrib.get("visible-to-user", "true").casefold() != "false"
    ]
    if len(controls) != 1:
        return None
    label = controls[0].attrib.get("text", "").strip()
    return False if label == "筛选" else True if label == "取消筛选" else None


def _first_time(labels: tuple[str, ...]) -> str | None:
    """返回行内第一个时间原文，不把无法解析的文案改写成时间。"""

    return next((label for label in labels if _TIME_RE.search(label)), None)


def _list_time(row: ET.Element) -> str | None:
    """只从已校准的时间字段读取会话时间，避免把预览或薪资当成时间。"""

    values = [
        node.attrib.get("text", "").strip()
        for node in row.iter()
        if node.attrib.get("visible-to-user", "true").casefold() != "false"
        and _resource_suffix(node) == "tv_time_v2"
    ]
    values = [value for value in values if value]
    return values[0] if len(values) == 1 else None


_MESSAGE_SEARCH_PLACEHOLDER = "搜索联系人、公司、聊天记录"


def _marker_in_viewport(
    node: ET.Element, viewport_bounds: tuple[int, int, int, int] | None,
) -> bool:
    """边界标记给出 bounds 时只承认与列表视口有交集的节点，排除离屏页脚。"""

    bounds = _parse_bounds(node.attrib.get("bounds"))
    if bounds is None or viewport_bounds is None:
        return True
    return (
        bounds[2] > viewport_bounds[0] and bounds[0] < viewport_bounds[2]
        and bounds[3] > viewport_bounds[1] and bounds[1] < viewport_bounds[3]
    )


def _screen_bounds(root: ET.Element) -> tuple[int, int, int, int] | None:
    """读取根节点或贴住屏幕左上角的最大可见区域作为屏幕视口。"""

    direct = _parse_bounds(root.attrib.get("bounds"))
    if direct is not None:
        return direct
    candidates = [
        bounds for node in root.iter()
        if (bounds := _parse_bounds(node.attrib.get("bounds"))) is not None
        and bounds[0] == 0 and bounds[1] == 0
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda item: (item[2] - item[0]) * (item[3] - item[1]))


def _search_box_at_list_top(
    root: ET.Element,
    node: ET.Element,
    viewport_bounds: tuple[int, int, int, int] | None,
) -> bool:
    """判断可见消息列表搜索框是否仍停留在页面上方，支持滚动到顶部证据。"""

    if _resource_suffix(node) != "et_input":
        return False
    class_name = node.attrib.get("class", "").casefold()
    if class_name and "edittext" not in class_name:
        return False
    input_text = node.attrib.get("text", "").strip()
    # 输入了其它查询文本说明已进入搜索状态，不再把该控件当作普通消息列表在顶部。
    if input_text and input_text != _MESSAGE_SEARCH_PLACEHOLDER:
        return False
    labels = _all_labels(node)
    owned = tuple(
        value
        for name in ("text", "hint", "content-desc", "content_description")
        if (value := node.attrib.get(name, "").strip())
    )
    if _MESSAGE_SEARCH_PLACEHOLDER not in labels + owned:
        return False
    bounds = _parse_bounds(node.attrib.get("bounds"))
    if bounds is None:
        return False
    screen = _screen_bounds(root)
    if screen is not None and (
        bounds[0] < screen[0] or bounds[1] < screen[1]
        or bounds[2] > screen[2] or bounds[3] > screen[3]
    ):
        return False
    if viewport_bounds is not None:
        # BOSS 顶部搜索框固定在 RecyclerView 列表上方；离开顶部后该控件消失。
        return bounds[3] <= viewport_bounds[1]
    if screen is None:
        return False
    return bounds[1] + (bounds[3] - bounds[1]) // 2 < screen[1] + (screen[3] - screen[1]) // 2


def _boundary_evidence(
    root: ET.Element,
    rows: tuple[ET.Element, ...],
    viewport_bounds: tuple[int, int, int, int] | None = None,
    *,
    page_kind: PageKind | None = None,
) -> tuple[str | None, str | None]:
    """读取行以外明确显示且位于视口内的列表边界标签，避免离屏页脚误判到底。"""

    parents = {child: parent for parent in root.iter() for child in parent}
    row_descendants = {node for row in rows for node in row.iter()}

    def _ancestors_visible(node: ET.Element) -> bool:
        """检查节点祖先未被 visible-to-user=false 隐藏。"""

        ancestor = parents.get(node)
        while ancestor is not None:
            if ancestor.attrib.get("visible-to-user", "true").casefold() == "false":
                return False
            ancestor = parents.get(ancestor)
        return True

    non_row_visible = tuple(
        node for node in root.iter()
        if node not in row_descendants
        and node.attrib.get("visible-to-user", "true").casefold() != "false"
        and _ancestors_visible(node)
    )
    visible_nodes = tuple(
        node for node in non_row_visible
        if _marker_in_viewport(node, viewport_bounds)
    )
    labels = tuple(
        value
        for node in visible_nodes
        for name in ("text", "content-desc", "content_description")
        if (value := node.attrib.get(name, "").strip())
    )
    folded = tuple(label.casefold() for label in labels)
    search_top = page_kind == PageKind.MESSAGES and sum(
        1 for node in non_row_visible
        if _search_box_at_list_top(root, node, viewport_bounds)
    ) == 1
    top = "top_visible" if search_top or any(
        "顶部" in label or label in {"top", "top_visible"} for label in folded
    ) else None
    bottom = "bottom_visible" if any(
        "没有更多" in label or "底部" in label or label in {"bottom", "bottom_visible"}
        for label in folded
    ) or any(
        _resource_suffix(node) == "tv_foot" and node.get("text") == "以上是30天内的联系人"
        and node.get("visible-to-user", "true") != "false"
        and _marker_in_viewport(node, viewport_bounds)
        for node in visible_nodes
    ) else None
    return top, bottom


def _badge(node: ET.Element) -> tuple[bool | None, int | None, str]:
    """读取语义明确的 XML 未读属性；通用 badge_view 或数字不作为标记。"""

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
        resource = _resource_suffix(child)
        labels = _all_labels(child)
        if resource == "badge_view":
            # 部分真机行把未读计数直接写在角标容器文本上；只接受纯数字计数，
            # 空容器或任意非角标数字仍不作为未读证据。
            value = next((label for label in labels if _COUNT_RE.fullmatch(label)), None)
            if value is not None:
                count = int(value)
                signals.append((count > 0, count, "visible_badge_count"))
            continue
        if resource not in {"unread_badge", "tv_unread_badge", "unread_count", "tv_unread_count"}:
            continue
        value = next((label for label in labels if _COUNT_RE.fullmatch(label)), None)
        if value is not None:
            count = int(value)
            signals.append((count > 0, count, "visible_badge_count"))
        else:
            signals.append((True, None, "explicit_unread_badge_marker"))
    if not signals:
        return None, None, "no_visible_unread_marker"
    if len({state for state, _, _ in signals}) > 1:
        return None, None, "conflicting_unread_markers"
    state = signals[0][0]
    count = next((value for _, value, _ in signals if value is not None), 0 if not state else None)
    evidence = "+".join(dict.fromkeys(source for _, _, source in signals))
    return state, count, evidence


def _visual_badge(
    row: ET.Element,
    frame: _PngFrame | None,
    viewport_bounds: tuple[int, int, int, int] | None,
    screenshot_issue: str | None,
) -> tuple[bool | None, str]:
    """核对姓名行右上角 badge overlay 与配对截图中的红色面积。"""

    if frame is None:
        return None, screenshot_issue or "screenshot_unavailable"
    badges = [node for node in row.iter() if _resource_suffix(node) == "badge_view"]
    if len(badges) != 1:
        return None, "badge_container_ambiguous"
    badge_bounds = _parse_bounds(badges[0].attrib.get("bounds"))
    row_bounds = _parse_bounds(row.attrib.get("bounds"))
    if badge_bounds is None or row_bounds is None:
        return None, "badge_bounds_unavailable"
    if (
        badge_bounds[0] < row_bounds[0] or badge_bounds[1] < row_bounds[1]
        or badge_bounds[2] > row_bounds[2] or badge_bounds[3] > row_bounds[3]
        or (viewport_bounds is not None and (
            badge_bounds[0] < viewport_bounds[0] or badge_bounds[1] < viewport_bounds[1]
            or badge_bounds[2] > viewport_bounds[2] or badge_bounds[3] > viewport_bounds[3]
        ))
    ):
        return None, "badge_clipped_or_misaligned"
    overlays = []
    for child in row.iter():
        if child is row or child is badges[0]:
            continue
        class_name = child.attrib.get("class", "").rsplit(".", 1)[-1]
        bounds = _parse_bounds(child.attrib.get("bounds"))
        if (
            class_name == "TextView" and bounds is not None
            and child.attrib.get("visible-to-user", "true").casefold() != "false"
            and badge_bounds[2] - bounds[2] <= 3
            and abs(bounds[1] - badge_bounds[1]) <= 3
            and bounds[0] >= badge_bounds[0] and bounds[3] <= badge_bounds[3]
            and 14 <= bounds[2] - bounds[0] <= 60
            and 14 <= bounds[3] - bounds[1] <= 60
        ):
            overlays.append(bounds)
    if len(overlays) > 1:
        return None, "badge_overlay_ambiguous"
    if len(overlays) == 1:
        region = overlays[0]
    else:
        # 精确的小角标容器（非包住头像的大空容器）可直接作为红点/计数区域；
        # 大容器或空容器仍无法定位，既不能判未读，也不能据空白判已读。
        area = (badge_bounds[2] - badge_bounds[0]) * (badge_bounds[3] - badge_bounds[1])
        if area <= 0 or area > 4096:
            return None, "badge_subcontrol_unavailable"
        region = badge_bounds
    try:
        pixels = _red_pixels(frame, region)
    except ValueError:
        # 非法行过滤器等惰性解码错误收敛为截图级证据，不冒出列表解析。
        return None, "screenshot_invalid"
    if pixels is None:
        return None, "badge_image_region_invalid"
    red, area = pixels
    # 标注正例约 1.4k 红像素，未标注顶行约 0.28k；30% 且至少 500 像素只确认完整角标。
    if red >= 500 and red * 100 >= area * 30:
        return True, "screenshot_red_badge"
    return None, "no_visible_unread_marker" if red == 0 else "badge_image_not_conclusive"


def _summary_from_row(
    row: ET.Element,
    index: int,
    *,
    frame: _PngFrame | None,
    viewport_bounds: tuple[int, int, int, int] | None,
    screenshot_issue: str | None,
    filter_source: str | None,
) -> ConversationSummary:
    """把一个 XML 行转换为会话事实，重复文本仍保留为不同顺序项。"""

    labels = _all_labels(row)
    explicit_contact = _field_by_marker(row, ("contact_name", "boss_name", "recruiter_name"))
    company = _field_by_marker(row, ("company", "公司"))
    job = _field_by_marker(row, ("job", "position", "职位", "岗位"))
    if company is None and job and job.count(" | ") == 1 and any(
        _resource_suffix(node) == "tv_position" and node.get("text") == job
        for node in row.iter()
    ):
        employer, position = (part.strip() for part in job.split(" | "))
        if employer and position:
            company, job = employer, position
    row_kind = " ".join(
        value for name in ("kind", "category", "conversation-type")
        if (value := row.attrib.get(name, "").strip().casefold())
    )
    if explicit_contact is None and (company or job or row_kind in {"hr", "recruiter"}):
        explicit_contact = _field_by_marker(row, ("tv_name",))
    contact = explicit_contact or _field_by_marker(row, ("tv_name",)) or (
        labels[0] if labels and (company or job or row_kind in {"hr", "recruiter"}) else None
    )
    timestamp_text = _list_time(row)
    preview = _field_by_marker(row, ("tv_msg",))
    message_id = sha256(preview.encode("utf-8")).hexdigest() if preview else None
    # 系统标记只看非预览标题字段；明确 HR 结构字段优先于可见标记，只有显式
    # system/notification 行类型始终优先判为 SYSTEM。
    visible_system_marker = _has_system_marker(_system_marker_labels(row))
    hr_structure = bool(explicit_contact or company or job or row_kind in {"hr", "recruiter"})
    kind_evidence: list[str] = []
    if row_kind in {"system", "notification"}:
        kind_evidence.append("explicit_system_type")
        kind = ConversationKind.SYSTEM
    elif hr_structure:
        kind = ConversationKind.HR
        if explicit_contact:
            kind_evidence.append("explicit_contact_field")
        if company:
            kind_evidence.append("explicit_company_field")
        if job:
            kind_evidence.append("explicit_job_field")
        if row_kind in {"hr", "recruiter"}:
            kind_evidence.append("explicit_hr_type")
    elif visible_system_marker:
        kind_evidence.append("visible_system_marker")
        kind = ConversationKind.SYSTEM
    else:
        kind = ConversationKind.UNKNOWN
        kind_evidence.append("no_explicit_hr_or_system_evidence")
    xml_unread, unread_count, xml_evidence = _badge(row)
    visual_unread, visual_evidence = _visual_badge(
        row, frame, viewport_bounds, screenshot_issue,
    )
    if xml_unread is False and visual_unread is True:
        unread, unread_evidence = None, "conflicting_xml_and_screenshot_evidence"
    elif xml_evidence == "conflicting_unread_markers":
        unread, unread_evidence = None, xml_evidence
    elif xml_unread is not None:
        unread, unread_evidence = xml_unread, xml_evidence
    else:
        unread, unread_evidence = visual_unread, visual_evidence
    bounds = _row_bounds(row, viewport_bounds)
    row_fields = {_resource_suffix(node) for node in row.iter()}
    complete_row = (
        sum(_resource_suffix(node) == "tv_name" for node in row.iter()) == 1
        and "tv_msg" in row_fields
        and bool({"tv_time", "tv_time_v2"} & row_fields)
    )
    if bounds is not None and viewport_bounds is not None:
        complete_row = complete_row and (
            bounds[0] >= viewport_bounds[0] and bounds[1] >= viewport_bounds[1]
            and bounds[2] <= viewport_bounds[2] and bounds[3] <= viewport_bounds[3]
            and bounds[3] - bounds[1] >= 100
        )
    if not complete_row:
        unread, unread_evidence = None, "row_incomplete_or_clipped"
    locator = f"bounds:{','.join(str(value) for value in bounds)}" if bounds else f"row:{index}"
    row_evidence = []
    resource = row.attrib.get("resource-id", "").strip()
    if resource:
        row_evidence.append(f"container_resource_id:{resource}")
    if message_id:
        row_evidence.append("preview_message_hash")
    if bounds:
        row_evidence.append("visible_bounds")
    if not bounds:
        row_evidence.append("viewport_row_order_only")
    if not complete_row:
        row_evidence.append("row_incomplete_or_clipped")
    row_evidence.append("screenshot_xml_paired" if frame is not None else "screenshot_unavailable")
    ref = ConversationRef(
        message_id=message_id,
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
        filter_source=filter_source,
    )


def _mark_ambiguity(items: tuple[ConversationSummary, ...]) -> tuple[ConversationSummary, ...]:
    """标记相同可见身份的重复行，不折叠其出现次数和顺序。"""

    identities: dict[tuple[str, ...], int] = {}
    for item in items:
        identity = conversation_identity(item.ref)
        if identity is not None:
            identities[identity] = identities.get(identity, 0) + 1
    return tuple(
        replace(item, ref=replace(item.ref, identity_ambiguous=True))
        if identities.get(conversation_identity(item.ref), 0) > 1
        else item
        for item in items
    )


def _list_page(
    page: PageState,
    xml: str,
    *,
    screenshot: bytes | None = None,
    screenshot_issue: str | None = None,
    filter_source: str | None = None,
) -> ListPage[ConversationSummary]:
    """解析配对的列表 XML/截图，保留筛选来源与不确定角标状态。"""

    root, _, parents = _tree(xml)
    rows = _row_candidates(root, parents)
    frame = None
    if screenshot is not None:
        try:
            frame = _decode_png(screenshot)
        except (ValueError, zlib.error, struct.error):
            screenshot_issue = "screenshot_invalid"
    listing = next((node for node in root.iter() if (
        node.attrib.get("class", "").rsplit(".", 1)[-1] == "RecyclerView"
        or _resource_suffix(node) == "recyclerview"
    )), None)
    viewport_bounds = _parse_bounds(listing.attrib.get("bounds")) if listing is not None else None
    if frame is not None:
        root_bounds = _parse_bounds(root.attrib.get("bounds"))
        if root_bounds is None:
            root_bounds = next((_parse_bounds(node.attrib.get("bounds")) for node in root.iter()
                                if _parse_bounds(node.attrib.get("bounds")) == (0, 0, frame.width, frame.height)), None)
        if root_bounds is not None and root_bounds != (0, 0, frame.width, frame.height):
            frame = None
            screenshot_issue = "screenshot_xml_size_mismatch"
    active = _filter_active(root)
    # 短列表可能收起筛选入口：消息列表存在 RecyclerView 且 XML 明确无筛选控件/
    # 面板容器时，当前列表没有可应用的筛选，按未筛选处理并保留缺控件证据；
    # 页面仍出现筛选控件但选中态无法识别时继续保守判 filter_state_unknown。
    filter_absent = (
        page.kind == PageKind.MESSAGES and listing is not None
        and not any(
            _resource_suffix(node) == "tv_filter" and node.get("visible-to-user") != "false"
            for node in root.iter()
        )
        and not any(_resource_suffix(node) == "ll_filter_container" for node in root.iter())
    )
    if filter_absent:
        active = False
        source = "unfiltered"
    elif filter_source is not None:
        source = filter_source
    elif active is True:
        source = "existing_filter"
    elif active is False:
        source = "unfiltered"
    else:
        source = "filter_state_unknown"
    filter_mode = source if source in {"all", "unread", "read"} else (
        ConversationFilterMode.ALL.value if active is False else None
    )
    items = _mark_ambiguity(tuple(
        _summary_from_row(
            row, index, frame=frame, viewport_bounds=viewport_bounds,
            screenshot_issue=screenshot_issue, filter_source=source,
        )
        for index, row in enumerate(rows)
    ))
    viewport = listing.attrib.get("resource-id") if listing is not None else None
    if viewport is None and listing is not None:
        viewport = listing.attrib.get("bounds")
    top_evidence, bottom_evidence = _boundary_evidence(
        root, rows, viewport_bounds, page_kind=page.kind,
    )
    signature = repr(tuple(
        (
            item.ref.message_id,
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
        filter_mode=filter_mode,
        filter_active=active,
        filter_source=source,
        status_evidence=("filter_control_absent",) if filter_absent else (),
        page=page,
        ui_xml=xml,
        screenshot=screenshot if frame is not None else None,
    )


def parse_conversation_list(
    page: PageState,
    xml: str,
    *,
    screenshot: bytes | None = None,
    screenshot_issue: str | None = None,
    filter_source: str | None = None,
) -> ListPage[ConversationSummary]:
    """解析调用方已取得的列表页面证据，不访问设备，也不声称页面仍然新鲜。

    供工作流在同一动作返回的 ``after`` 截图上重建视口，避免为同一页面重复读取
    设备。``page`` 必须是 ``PageState``，``xml`` 必须是非空 ``str``；截图按
    ``_list_page`` 既有规则做配对校验。解析结果与直接读取该页面一致，但本函数
    不重新采集，也不证明距上次读取的页面变化。
    """

    if not isinstance(page, PageState):
        raise ValueError("page must be a PageState")
    if not isinstance(xml, str) or not xml.strip():
        raise ValueError("xml must be a non-empty str")
    return _list_page(
        page, xml, screenshot=screenshot, screenshot_issue=screenshot_issue,
        filter_source=filter_source,
    )
