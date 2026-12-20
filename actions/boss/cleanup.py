"""在消息列表按唯一身份删除一个 BOSS 会话，单次确认且可证明成功或返回未知。

本模块只实现 B4 删除动作：调用方给定一个 `ConversationRef`，动作在当前消息列表
重新定位唯一目标，长按行弹出行内浮层，点击浮层“删除消息”，在“温馨提示”确认框
核对目标联系人后只点击一次“删除”，再重读列表核验对话框消失、目标行消失且至少
一个删除前邻近锚点（目标两侧最近的身份完整会话）仍在。删除不可逆：任一步骤无法
唯一确认或页面无法解释时返回 unknown，绝不自动重试或二次点击。每次点击后只重读
一次页面，不做等待轮询或自动重试，以保持“结果不确定即 unknown”的合同。候选资格（天数、拒绝例外、是否包含
未读等）属于工作流策略，不在本动作内判定。
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import TYPE_CHECKING

from actions.device.interface import DeviceError, DeviceKey

from . import messages, navigation
from .messages import ConversationRef, ConversationSummary
from .types import (
    BossActionError,
    DeleteConversationResult,
    ListPage,
    PageKind,
    PageState,
    RecoveryEvidence,
)

if TYPE_CHECKING:
    from .actions import BossActions


# 2026-12-07 实机校准：会话行约 850ms 长按弹出行内浮层，选项为“置顶消息/删除消息”。
LONG_PRESS_MS = 850
# 2026-12-09 实机校准：MIUI 偶发丢弃注入的长按；仅当长按后仍是原消息列表（无菜单、
# 无副作用）时，在同一行矩形上重按一次，最多尝试两次。删除点击仍只发生一次。
MENU_OPEN_ATTEMPTS = 2
MENU_PIN_LABEL = "置顶消息"
MENU_DELETE_LABEL = "删除消息"
DIALOG_TITLE = "温馨提示"
DIALOG_CANCEL_LABEL = "取消"
DIALOG_CONFIRM_LABEL = "删除"
_LABEL_FIELDS = ("text", "content-desc", "content_description")
_BODY_RE = re.compile(r"确认删除与(.+?)的聊天吗[？?]")


@dataclass(frozen=True)
class _ListSnapshot:
    """保存一次列表解析结果：根元素、行元素和配对的会话事实。"""

    root: ET.Element
    rows: tuple[ET.Element, ...]
    items: tuple[ConversationSummary, ...]


@dataclass
class _Progress:
    """保存删除过程中累积的页面、证据、目标键和确认点击次数。"""

    page_before: PageState | None = None
    last_page: PageState | None = None
    before: RecoveryEvidence | None = None
    menu: RecoveryEvidence | None = None
    confirmation: RecoveryEvidence | None = None
    after: RecoveryEvidence | None = None
    target_key: str | None = None
    confirm_clicks: int = 0


def _visible(node: ET.Element) -> bool:
    """判断节点当前对用户可见且未被禁用。"""

    return (
        node.attrib.get("visible-to-user", "true").casefold() != "false"
        and node.attrib.get("enabled", "true").casefold() != "false"
    )


def _normalized(value: str) -> str:
    """移除空白并折叠大小写，同时保留标点供弹窗正文匹配。"""

    return "".join(char for char in value.casefold() if not char.isspace())


def _contact_normalized(value: str) -> str:
    """移除联系人身份中的空白和 Unicode 标点并折叠大小写。"""

    return "".join(
        char for char in value.casefold()
        if not char.isspace() and not unicodedata.category(char).startswith("P")
    )


def _label_nodes(root: ET.Element, label: str) -> list[ET.Element]:
    """返回子树内文本或描述精确等于标签的可见节点。"""

    return [
        node for node in root.iter()
        if _visible(node)
        and any(node.attrib.get(name, "").strip() == label for name in _LABEL_FIELDS)
    ]


def _clickable_label_targets(root: ET.Element, label: str) -> list[tuple[ET.Element, tuple[int, int, int, int]]]:
    """把每个精确标签解析到最近的可点击祖先（或自身），按边界去重返回。

    真机按钮常是外层可点击容器包裹一个不可点击文本；点击实际落在容器上，
    因此按“最近可点击祖先或自身”解析，边界相同只计一个目标。
    """

    parents = {child: parent for parent in root.iter() for child in parent}
    targets: dict[tuple[int, int, int, int], ET.Element] = {}
    for node in _label_nodes(root, label):
        current: ET.Element | None = node
        while current is not None and messages._parse_bounds(current.attrib.get("bounds")) is None:
            current = parents.get(current)
        while current is not None and current.attrib.get("clickable", "").casefold() != "true":
            current = parents.get(current)
        if current is None or not _visible(current):
            continue
        bounds = messages._parse_bounds(current.attrib.get("bounds"))
        if bounds is None:
            continue
        targets.setdefault(bounds, current)
    return [(element, bounds) for bounds, element in targets.items()]


def _capture(
    actions: BossActions,
    page: PageState,
    xml: str | None,
    deadline: float,
    operation_id: str,
    *,
    require: bool,
) -> RecoveryEvidence | None:
    """配对当前页面、XML 与截图；require 时截图失败直接抛出，不采集残缺证据。"""

    if xml is None:
        return None
    try:
        screenshot = actions.device.screenshot(
            timeout_s=messages._remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
    except DeviceError as error:
        if require:
            raise messages._error(
                actions, error.reason, operation_id, page, device_error=error
            ) from error
        screenshot = b""
    return RecoveryEvidence(page=page, ui_xml=xml, screenshot=screenshot, candidates=())


def _snapshot(xml: str) -> _ListSnapshot:
    """复用 B3 行发现与身份归一，返回根、行元素和对应会话事实。"""

    root, _, parents = messages._tree(xml)
    rows = messages._row_candidates(root, parents)
    listing = next(
        (
            node for node in root.iter()
            if node.attrib.get("class", "").rsplit(".", 1)[-1] == "RecyclerView"
            or messages._resource_suffix(node) == "recyclerview"
        ),
        None,
    )
    viewport_bounds = (
        messages._parse_bounds(listing.attrib.get("bounds")) if listing is not None else None
    )
    items = messages._mark_ambiguity(tuple(
        messages._summary_from_row(
            row, index, frame=None, viewport_bounds=viewport_bounds,
            screenshot_issue="screenshot_not_captured", filter_source=None,
        )
        for index, row in enumerate(rows)
    ))
    return _ListSnapshot(root=root, rows=rows, items=items)


def _matches(
    snapshot: _ListSnapshot, ref: ConversationRef
) -> list[tuple[int, ET.Element, ConversationSummary]]:
    """按 B3 统一身份规则在当前视口匹配会话，返回下标、行元素和会话事实。"""

    return [
        (index, row, item)
        for index, (row, item) in enumerate(zip(snapshot.rows, snapshot.items))
        if messages.matches_conversation_ref(item, ref)
    ]


def _target_key(summary: ConversationSummary) -> str:
    """由会话显式身份派生不可逆短键，避免把联系人/公司写入 trace 或摘要。"""

    ref = summary.ref
    payload = "|".join(messages.conversation_identity(ref) or ())
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _neighbor_keys(
    items: tuple[ConversationSummary, ...], target_index: int
) -> tuple[tuple[str, ...], ...]:
    """返回删除前目标上下两侧最近的身份完整会话，供删除后核对列表未整体变化。

    从目标行向两侧逐行向外扫描，各取最近一个身份字段完整
    （`messages.conversation_identity` 非 None）的会话，最多得到上侧、下侧各一个
    锚点。目标位于视口第一行或最后一行、紧邻行缺公司及预览哈希等身份不完整时，仍能
    命中更远一行的完整身份；某一侧在当前视口内找不到完整身份行则不产生该侧锚点。
    两侧都没有时返回空元组，调用方继续按 `unknown/anchor_missing` 处理。
    """

    keys: list[tuple[str, ...]] = []
    for step in (-1, 1):
        index = target_index + step
        while 0 <= index < len(items):
            key = messages.conversation_identity(items[index].ref)
            if key is not None:
                keys.append(key)
                break
            index += step
    return tuple(keys)


def _long_press(
    actions: BossActions,
    bounds: tuple[int, int, int, int],
    page: PageState,
    deadline: float,
    operation_id: str,
) -> None:
    """校验行矩形位于屏幕内后，通过公共设备原语原地长按一次。"""

    left, top, right, bottom = bounds
    try:
        size = actions._cached_screen_size(
            timeout_s=messages._remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
        if not (0 <= left < right <= size.width and 0 <= top < bottom <= size.height):
            raise messages._error(actions, "target_out_of_bounds", operation_id, page)
        actions.device.long_press(
            (left + right) // 2, (top + bottom) // 2, LONG_PRESS_MS,
            timeout_s=messages._remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
    except DeviceError as error:
        raise messages._error(
            actions, error.reason, operation_id, page, device_error=error
        ) from error


def _contains(
    outer: tuple[int, int, int, int], inner: tuple[int, int, int, int]
) -> bool:
    """判断外框是否完整包含内框，用于把菜单项绑定到弹出层外框。"""

    return (
        outer[0] <= inner[0] and outer[1] <= inner[1]
        and inner[2] <= outer[2] and inner[3] <= outer[3]
    )


def _menu_belongs_to_row(
    surface: tuple[int, int, int, int],
    row: tuple[int, int, int, int],
    press_x: int,
) -> bool:
    """按弹出层外框判断浮层是否贴靠长按前记录的目标行，不依赖内缩选项矩形。"""

    surface_left, surface_top, surface_right, surface_bottom = surface
    row_left, row_top, row_right, row_bottom = row
    # 弹出层外框必须严格窄于目标行，避免把全屏 hierarchy 误当成浮层。
    if (surface_right - surface_left) >= (row_right - row_left):
        return False
    # 长按点必须落在弹出层横向范围内，避免把别处的同名浮层误绑到目标行。
    if not (surface_left <= press_x <= surface_right):
        return False
    # 弹出层与目标行必须在同一水平带内。
    if surface_right < row_left or surface_left > row_right:
        return False
    height = row_bottom - row_top
    if height <= 0:
        return False
    # 纵向相交，或起点与行边界相邻且距离不超过一行高度，都视为贴靠目标行。
    if surface_top <= row_bottom and surface_bottom >= row_top:
        return True
    gap = min(
        abs(surface_top - row_top),
        abs(surface_top - row_bottom),
        abs(surface_bottom - row_top),
        abs(surface_bottom - row_bottom),
    )
    return gap <= height


def _common_surface(
    root: ET.Element,
    first: ET.Element,
    second: ET.Element,
) -> tuple[int, int, int, int] | None:
    """取两菜单项共同祖先中离 hierarchy 最近且带有效 bounds 的节点作为弹出层外框。

    真实 hierarchy 根节点只有 rotation 没有 bounds，弹出层外框落在首个 FrameLayout
    子节点；因此不能读 root 的 bounds，而要在两项父链的共同祖先里由浅到深找第一个
    带 bounds 的节点。共同祖先是一条线性链，最浅候选唯一；若最浅候选是全屏容器或
    外框不合几何约束，由 `_menu_target` 判为身份不符而不猜测。
    """

    parents = {child: parent for parent in root.iter() for child in parent}

    def ancestors(node: ET.Element) -> list[ET.Element]:
        """沿父链返回由近到远的祖先节点，末端为根。"""

        chain: list[ET.Element] = []
        current = parents.get(node)
        while current is not None:
            chain.append(current)
            current = parents.get(current)
        return chain

    second_ancestors = set(ancestors(second))
    # reversed 后由离 hierarchy 最近的祖先开始，第一个带有效 bounds 的共同祖先即外框。
    for ancestor in reversed(ancestors(first)):
        if ancestor is root or ancestor not in second_ancestors:
            continue
        bounds = messages._parse_bounds(ancestor.attrib.get("bounds"))
        if bounds is not None:
            return bounds
    return None


def _menu_target(
    root: ET.Element,
    row_bounds: tuple[int, int, int, int],
    press_x: int,
) -> tuple[str, tuple[int, int, int, int] | None]:
    """要求浮层内恰好一个“置顶消息”和一个“删除消息”，并绑定到长按前的目标行。"""

    pins = _clickable_label_targets(root, MENU_PIN_LABEL)
    deletes = _clickable_label_targets(root, MENU_DELETE_LABEL)
    if len(pins) > 1 or len(deletes) > 1:
        return "menu_ambiguous", None
    if not pins or not deletes:
        return "menu_unavailable", None
    delete_bounds = deletes[0][1]
    # 真实 hierarchy 根节点无 bounds；外框取两项共同祖先中最近的带 bounds 节点。
    surface = _common_surface(root, pins[0][0], deletes[0][0])
    if surface is None:
        return "menu_identity_mismatch", None
    if not (_contains(surface, pins[0][1]) and _contains(surface, delete_bounds)):
        return "menu_identity_mismatch", None
    if not _menu_belongs_to_row(surface, row_bounds, press_x):
        return "menu_identity_mismatch", None
    return "ok", delete_bounds


def _menu_host_matches(before: PageState, menu_page: PageState) -> bool:
    """判定长按后页面能否承载本次目标浮层：消息列表，或同前台同 Activity 的纯浮层未知页。

    浮层独占时 BOSS 的 hierarchy 只剩弹出层节点，通用页面识别会得 `UNKNOWN`。此类
    页面只有在唯一菜单项与 surface 几何已单独通过、且前台包与 Activity 都与长按前
    完全一致时才允许继续；其他未知页或任何非消息列表页一律拒绝。这里只为 B4 的
    overlay-only 菜单局部放行，不修改通用页面 classifier。
    """

    if menu_page.package != before.package:
        return False
    if menu_page.kind == PageKind.MESSAGES:
        return True
    if menu_page.kind != PageKind.UNKNOWN:
        return False
    return bool(menu_page.package) and bool(menu_page.activity) and (
        menu_page.activity == before.activity
    )


def _close_menu(
    actions: BossActions,
    ref: ConversationRef,
    page: PageState | None,
    deadline: float,
    operation_id: str,
) -> bool:
    """点“删除消息”前放弃时按一次 BACK 关浮层，并核验仍回原列表且目标行仍在。"""

    # 前台已不是 BOSS 时按 BACK 会误操作其他应用，直接判为未确认。
    if page is not None and page.package is not None and page.package != actions.boss_package:
        return False
    try:
        actions.device.press_key(
            DeviceKey.BACK,
            timeout_s=messages._remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
    except DeviceError:
        return False
    try:
        new_page, new_xml = messages._read_page(actions, deadline, operation_id)
    except (BossActionError, DeviceError):
        return False
    if new_page.kind != PageKind.MESSAGES or new_xml is None:
        return False
    try:
        snapshot = _snapshot(new_xml)
    except ET.ParseError:
        return False
    return len(_matches(snapshot, ref)) == 1


def _same_foreground(before: PageState | None, current: PageState) -> bool:
    """判断确认页与动作前页面的前台包与 Activity 是否完全相同且均非空。"""

    if before is None:
        return False
    return (
        bool(current.package) and bool(current.activity)
        and current.package == before.package
        and current.activity == before.activity
    )


def _screen_bounds(
    actions: BossActions,
    page: PageState,
    deadline: float,
    operation_id: str,
) -> tuple[int, int] | None:
    """读取屏幕宽高；失败返回 None，调用方据此跳过全屏比对但不放宽其它几何。"""

    try:
        size = actions.device.get_screen_size(
            timeout_s=messages._remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
    except DeviceError:
        return None
    return size.width, size.height


def _proprietary_confirmation_verdict(
    root: ET.Element,
    expected_contact: str,
    *,
    screen_size: tuple[int, int] | None = None,
) -> tuple[str, tuple[int, int, int, int] | None]:
    """严格识别 BOSS 专有删除确认框并返回唯一删除按钮边界。

    这是 B4 局部兼容结构，只接受精确命中：唯一 `cl_container`、其内唯一
    `tv_title=温馨提示`、唯一 `tv_content` 全文严格匹配“确认删除与 <联系人> 的聊天吗？”
    且归一后精确等于目标联系人（非子串）、全页唯一 `ll_buttons` 内恰好一个可点击
    “取消”和“删除”、标题/正文在 `cl_container` 内、按钮栏在容器内或紧邻其下方、
    外框并集为有限尺寸 surface（不能是全屏 hierarchy）。任一不满足返回明确状态与
    None，调用方据此零点放弃。
    """

    containers = [
        node for node in root.iter()
        if _visible(node) and messages._resource_suffix(node) == "cl_container"
    ]
    if not containers:
        return "confirmation_unavailable", None
    if len(containers) > 1:
        return "confirmation_ambiguous", None
    container = containers[0]

    titles = [
        node for node in container.iter()
        if _visible(node) and messages._resource_suffix(node) == "tv_title"
    ]
    if len(titles) != 1 or titles[0].attrib.get("text", "").strip() != DIALOG_TITLE:
        return "title_missing", None
    title = titles[0]

    contents = [
        node for node in container.iter()
        if _visible(node) and messages._resource_suffix(node) == "tv_content"
    ]
    if len(contents) != 1:
        return "body_missing", None
    content = contents[0]
    raw = content.attrib.get("text", "").strip() or content.attrib.get(
        "content-desc", ""
    ).strip()
    match = _BODY_RE.fullmatch(raw)
    if match is None:
        return "body_missing", None
    captured = _contact_normalized(match.group(1))
    expected = _contact_normalized(expected_contact)
    if not expected or captured != expected:
        return "contact_mismatch", None

    # 按钮栏可能位于 cl_container 内（旧布局），也可能是其下方独立的
    # btn_container_view/ll_buttons（2026-12-09 实机布局：cl_container 只含标题+正文）。
    # 因此在整个当前 XML 里取唯一可见 ll_buttons，要求唯一的取消/删除都在该栏内，
    # 且整页不再出现第二组取消/删除候选。
    bars = [
        node for node in root.iter()
        if _visible(node) and messages._resource_suffix(node) == "ll_buttons"
    ]
    if len(bars) != 1:
        return "buttons_mismatch", None
    bar = bars[0]
    bar_bounds = messages._parse_bounds(bar.attrib.get("bounds"))
    if bar_bounds is None:
        return "buttons_mismatch", None

    bar_cancels = _clickable_label_targets(bar, DIALOG_CANCEL_LABEL)
    bar_confirms = _clickable_label_targets(bar, DIALOG_CONFIRM_LABEL)
    if len(bar_cancels) != 1 or len(bar_confirms) != 1:
        return "buttons_mismatch", None
    if len(_clickable_label_targets(root, DIALOG_CANCEL_LABEL)) != 1:
        return "buttons_mismatch", None
    if len(_clickable_label_targets(root, DIALOG_CONFIRM_LABEL)) != 1:
        return "buttons_mismatch", None
    cancel_bounds = bar_cancels[0][1]
    confirm_bounds = bar_confirms[0][1]
    if cancel_bounds == confirm_bounds:
        return "buttons_mismatch", None
    if not (_contains(bar_bounds, cancel_bounds) and _contains(bar_bounds, confirm_bounds)):
        return "buttons_mismatch", None

    title_bounds = messages._parse_bounds(title.attrib.get("bounds"))
    content_bounds = messages._parse_bounds(content.attrib.get("bounds"))
    container_bounds = messages._parse_bounds(container.attrib.get("bounds"))
    if container_bounds is None:
        return "confirmation_identity_mismatch", None
    for inner in (title_bounds, content_bounds):
        if inner is None or not _contains(container_bounds, inner):
            return "confirmation_identity_mismatch", None
    # 按钮栏在容器内（旧布局）或容器下方紧邻（实机布局）都接受；跨容器时要求
    # 水平投影相交且纵向相邻，避免把无关的两块拼成确认框。
    if not _contains(container_bounds, bar_bounds):
        horizontal_overlap = max(container_bounds[0], bar_bounds[0]) < min(
            container_bounds[2], bar_bounds[2]
        )
        gap = bar_bounds[1] - container_bounds[3]
        if not horizontal_overlap or not 0 <= gap <= 300:
            return "confirmation_identity_mismatch", None
    # 以外框并集为弹层 surface；必须有限尺寸，不能铺满整屏。
    surface = (
        min(container_bounds[0], bar_bounds[0]),
        min(container_bounds[1], bar_bounds[1]),
        max(container_bounds[2], bar_bounds[2]),
        max(container_bounds[3], bar_bounds[3]),
    )
    if screen_size is not None:
        screen_width, screen_height = screen_size
        if (surface[2] - surface[0]) >= screen_width and (
            surface[3] - surface[1]
        ) >= screen_height:
            return "confirmation_identity_mismatch", None
    return "ok", confirm_bounds


def _dialog_verdict(
    root: ET.Element,
    expected_contact: str,
    *,
    screen_size: tuple[int, int] | None = None,
) -> tuple[str, tuple[int, int, int, int] | None]:
    """核对确认框：优先标准弹窗子树，缺失时回退 B4 专有删除确认结构。"""

    roots = navigation.dialog_roots(root)
    if not roots:
        # 通用页面识别不变；标准弹窗缺失时只尝试严格命中的 B4 专有结构。
        return _proprietary_confirmation_verdict(
            root, expected_contact, screen_size=screen_size
        )
    if len(roots) > 1:
        return "confirmation_ambiguous", None
    dialog = roots[0]
    if not _label_nodes(dialog, DIALOG_TITLE):
        return "title_missing", None
    bodies = [
        node.attrib.get(name, "").strip()
        for node in dialog.iter() if _visible(node)
        for name in _LABEL_FIELDS
        if node.attrib.get(name, "").strip()
        and _BODY_RE.fullmatch(node.attrib.get(name, "").strip())
    ]
    if len(bodies) != 1:
        return "body_missing", None
    match = _BODY_RE.fullmatch(bodies[0])
    if match is None:
        return "body_missing", None
    captured = _contact_normalized(match.group(1))
    expected = _contact_normalized(expected_contact)
    if not expected or captured != expected:
        return "contact_mismatch", None
    cancels = _clickable_label_targets(dialog, DIALOG_CANCEL_LABEL)
    confirms = _clickable_label_targets(dialog, DIALOG_CONFIRM_LABEL)
    if len(cancels) != 1 or len(confirms) != 1:
        return "buttons_mismatch", None
    return "ok", confirms[0][1]


def _result(
    *,
    status: str,
    reason: str | None,
    target_key: str | None,
    page_before: PageState | None,
    page_after: PageState | None,
    before: RecoveryEvidence | None,
    menu: RecoveryEvidence | None,
    confirmation: RecoveryEvidence | None,
    after: RecoveryEvidence | None,
    confirm_clicks: int,
) -> DeleteConversationResult:
    """构造删除结果；确认点击发生后若未证明成功，删除效果按可能已发生处理。"""

    return DeleteConversationResult(
        status=status,
        reason=reason,
        target_key=target_key,
        page_before=page_before,
        page_after=page_after,
        before=before,
        menu=menu,
        confirmation=confirmation,
        after=after,
        confirm_clicks=confirm_clicks,
        effect_may_have_occurred=confirm_clicks >= 1 and status != "deleted",
    )


def delete_conversation(
    actions: BossActions,
    ref: ConversationRef,
    *,
    deadline: float,
    operation_id: str,
    before: ListPage[ConversationSummary] | None = None,
) -> DeleteConversationResult:
    """按唯一身份删除一个会话；成功可证明，其余不确定一律 unknown 且不重试。

    ``before`` 是调用方刚选目标时消费的列表视口：当其页面仍是消息列表且带有
    原始 XML 时，本动作只读一次前台作为“仍在同一 BOSS 消息页”守卫，然后复用
    该 XML 作为动作前证据，跳过阶段 1 的重复整页读取与截图；前台包名或 Activity
    不符时按 ``not_performed/unsupported_page`` 零点返回。``before`` 缺失或不可用时
    保持原有完整读取行为，不抛错。后续判定、证据结构、点击次数和 unknown 合同不变。
    """

    if not isinstance(ref, ConversationRef):
        raise ValueError("ref must be a ConversationRef")
    # 身份字段不足时无法跨视口唯一重定位，零点返回，不触发任何设备动作。
    if messages.conversation_identity(ref) is None:
        return _result(
            status="not_performed", reason="identity_incomplete", target_key=None,
            page_before=None, page_after=None, before=None, menu=None,
            confirmation=None, after=None, confirm_clicks=0,
        )

    progress = _Progress()

    def finish(status: str, reason: str | None) -> DeleteConversationResult:
        """用当前已采集证据和确认点击次数收敛结果。"""

        return _result(
            status=status, reason=reason, target_key=progress.target_key,
            page_before=progress.page_before, page_after=progress.last_page,
            before=progress.before, menu=progress.menu,
            confirmation=progress.confirmation, after=progress.after,
            confirm_clicks=progress.confirm_clicks,
        )

    # 阶段 1：读取消息列表并保存动作前证据（截图 + XML + 前台）。调用方已传入
    # 刚消费的列表视口时，只用一次前台读取确认仍在同一 BOSS 消息页，复用其 XML
    # 与截图，省掉重复的整页 dump 与截图；前台不符按“页面不是消息列表”零点返回。
    reused_before = (
        before is not None
        and before.page is not None
        and before.page.kind is PageKind.MESSAGES
        and isinstance(before.ui_xml, str)
        and bool(before.ui_xml.strip())
    )
    if reused_before:
        try:
            foreground = actions.device.get_foreground_app(
                timeout_s=messages._remaining(
                    actions, deadline, operation_id, before.page
                ),
                parent_operation_id=operation_id,
            )
        except (BossActionError, DeviceError) as error:
            progress.last_page = getattr(error, "page", None) or before.page
            return finish("unknown", error.reason)
        progress.page_before = before.page
        progress.last_page = before.page
        if (
            foreground.package != actions.boss_package
            or foreground.activity != before.page.activity
        ):
            return finish("not_performed", "unsupported_page")
        page = before.page
        xml = before.ui_xml
        progress.before = RecoveryEvidence(
            page=page, ui_xml=xml, screenshot=before.screenshot or b"", candidates=(),
        )
    else:
        try:
            page, xml = messages._read_page(actions, deadline, operation_id)
            progress.page_before = page
            progress.last_page = page
            if page.kind != PageKind.MESSAGES:
                return finish("not_performed", "unsupported_page")
            if xml is None:
                return finish("unknown", "page_unreadable")
            progress.before = _capture(
                actions, page, xml, deadline, operation_id, require=True
            )
        except (BossActionError, DeviceError) as error:
            progress.last_page = getattr(error, "page", None) or progress.last_page
            return finish("unknown", error.reason)

    # 阶段 2：要求身份字段充足并按最新 XML 唯一重定位目标；任何歧义零点击返回。
    if messages.conversation_identity(ref) is None:
        return finish("not_performed", "identity_incomplete")
    try:
        snapshot = _snapshot(xml)
    except ET.ParseError:
        return finish("unknown", "page_unreadable")
    matches = _matches(snapshot, ref)
    if not matches:
        return finish("not_performed", "target_unavailable")
    if len(matches) > 1 or matches[0][2].ref.identity_ambiguous or ref.identity_ambiguous:
        return finish("not_performed", "target_ambiguous")
    target_index, _, target_item = matches[0]
    progress.target_key = _target_key(target_item)
    if target_item.bounds is None:
        return finish("not_performed", "target_unavailable")
    expected_contact = target_item.ref.contact or ref.contact
    if not expected_contact:
        return finish("not_performed", "identity_incomplete")
    neighbors = _neighbor_keys(snapshot.items, target_index)

    # 阶段 3：长按目标行中心，用长按前的行矩形把浮层绑定到本次目标。本机 MIUI
    # 偶发丢弃注入的长按；仅当长按后页面仍是原消息列表（无菜单、无副作用）时，
    # 在同一行矩形上重按一次，最多尝试两次；唯一删除点击仍只发生一次。
    target_bounds = target_item.bounds
    press_x = (target_bounds[0] + target_bounds[2]) // 2

    def abandon_menu(reason: str) -> DeleteConversationResult:
        """点“删除消息”前放弃：按一次 BACK 关浮层并核验回到原列表目标行。"""

        if _close_menu(actions, ref, progress.last_page, deadline, operation_id):
            return finish("not_performed", reason)
        return finish("not_performed", "menu_close_unconfirmed")

    menu_page: PageState | None = None
    menu_xml: str | None = None
    verdict: str | None = None
    option_bounds: tuple[int, int, int, int] | None = None
    for _attempt in range(MENU_OPEN_ATTEMPTS):
        try:
            _long_press(actions, target_bounds, page, deadline, operation_id)
        except BossActionError as error:
            return finish("unknown", error.reason)
        try:
            menu_page, menu_xml = messages._read_page(actions, deadline, operation_id)
            progress.last_page = menu_page
        except (BossActionError, DeviceError) as error:
            progress.last_page = getattr(error, "page", None) or progress.last_page
            return abandon_menu(error.reason)
        if menu_xml is None:
            return abandon_menu("page_unreadable")
        try:
            menu_root = ET.fromstring(menu_xml)
        except ET.ParseError:
            return abandon_menu("page_unreadable")
        # 先在最新浮层 XML 内定位唯一置顶/删除项并绑定到长按前目标行几何。
        verdict, option_bounds = _menu_target(menu_root, target_bounds, press_x)
        if verdict == "ok" and option_bounds is not None:
            break
        # 只在“菜单项完全不出现（既无置顶也无删除）且页面仍是原消息列表”时，才判定
        # 长按被丢弃并允许重按一次；菜单已出现但缺项/几何不符/歧义，或页面已变化时，
        # 立即按原保守合同放弃，不重复长按。
        menu_absent = (
            verdict == "menu_unavailable"
            and menu_page.kind == PageKind.MESSAGES
            and not _clickable_label_targets(menu_root, MENU_PIN_LABEL)
            and not _clickable_label_targets(menu_root, MENU_DELETE_LABEL)
        )
        if not menu_absent:
            break
    progress.menu = _capture(
        actions, menu_page, menu_xml, deadline, operation_id, require=False
    )
    if verdict != "ok" or option_bounds is None:
        return abandon_menu(verdict or "menu_unavailable")
    # 几何通过后再做最终页类型 gate：浮层独占时页面可能被判 UNKNOWN。
    if not _menu_host_matches(page, menu_page):
        return abandon_menu("menu_identity_mismatch")

    # 阶段 4：点击“删除消息”一次；随后只重读一次，要求出现匹配的确认框。
    try:
        messages._tap_node(actions, option_bounds, menu_page, deadline, operation_id)
    except BossActionError as error:
        return finish("unknown", error.reason)
    try:
        confirm_page, confirm_xml = messages._read_page(actions, deadline, operation_id)
        progress.last_page = confirm_page
    except (BossActionError, DeviceError) as error:
        progress.last_page = getattr(error, "page", None) or progress.last_page
        return finish("unknown", error.reason)
    if confirm_xml is None:
        return finish("unknown", "page_unreadable")
    progress.confirmation = _capture(
        actions, confirm_page, confirm_xml, deadline, operation_id, require=False
    )
    # 标准弹窗仍按原流程；BOSS 专有确认框只在通用分类为 UNKNOWN 且前后
    # 前台包与 Activity 完全相同、专有结构严格命中时放行，其余 kind/前台变化拒绝。
    standard_dialog = confirm_page.kind == PageKind.DIALOG
    proprietary_overlay = confirm_page.kind == PageKind.UNKNOWN and _same_foreground(
        page, confirm_page
    )
    if not standard_dialog and not proprietary_overlay:
        return finish("not_performed", "confirmation_unavailable")
    try:
        confirm_root = ET.fromstring(confirm_xml)
    except ET.ParseError:
        return finish("unknown", "page_unreadable")
    # 仅专有 overlay 需要屏幕尺寸做全屏排除；标准弹窗不额外读取设备。
    screen_size = (
        None if standard_dialog
        else _screen_bounds(actions, confirm_page, deadline, operation_id)
    )
    verdict, confirm_bounds = _dialog_verdict(
        confirm_root, expected_contact, screen_size=screen_size
    )
    if verdict != "ok" or confirm_bounds is None:
        return finish("not_performed", verdict)

    # 阶段 5：只点击一次“删除”，随后只重读一次并核验删除结果。
    try:
        messages._tap_node(actions, confirm_bounds, confirm_page, deadline, operation_id)
    except BossActionError as error:
        # 点击可能已被派发；无法确认时按删除可能生效的 unknown 处理。
        progress.confirm_clicks = 1
        return finish("unknown", error.reason)
    progress.confirm_clicks = 1
    try:
        after_page, after_xml = messages._read_page(actions, deadline, operation_id)
        progress.last_page = after_page
    except (BossActionError, DeviceError) as error:
        progress.last_page = getattr(error, "page", None) or progress.last_page
        return finish("unknown", error.reason)
    if after_xml is None:
        return finish("unknown", "page_unreadable")
    progress.after = _capture(
        actions, after_page, after_xml, deadline, operation_id, require=False
    )
    if after_page.kind != PageKind.MESSAGES:
        reason = "dialog_still_present" if after_page.kind == PageKind.DIALOG else "left_messages"
        return finish("unknown", reason)
    try:
        after_snapshot = _snapshot(after_xml)
    except ET.ParseError:
        return finish("unknown", "page_unreadable")
    if _matches(after_snapshot, ref):
        return finish("unknown", "target_still_present")
    after_keys = {
        key for key in (
            messages.conversation_identity(item.ref) for item in after_snapshot.items
        )
        if key is not None
    }
    if not any(key in after_keys for key in neighbors):
        return finish("unknown", "anchor_missing")
    return finish("deleted", None)


__all__ = [
    "DIALOG_CANCEL_LABEL",
    "DIALOG_CONFIRM_LABEL",
    "DIALOG_TITLE",
    "LONG_PRESS_MS",
    "MENU_DELETE_LABEL",
    "MENU_PIN_LABEL",
    "delete_conversation",
]
