"""应用、等待确认和恢复会话列表筛选状态。"""

from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from dataclasses import replace
from typing import TYPE_CHECKING

from actions.device.interface import DeviceError, DeviceKey

from .._xml import _parse_bounds, _resource_suffix
from ..types import BossActionError, ListPage, PageKind, PageState
from .identity import conversation_identity
from .models import ConversationFilterMode, ConversationKind, ConversationSummary
from .runtime import (
    _error, _read_list_snapshot, _read_page, _remaining, _require_messages,
)

if TYPE_CHECKING:
    from ..actions import BossActions


_FILTER_LABELS = {
    ConversationFilterMode.ALL: ("全部", "all"),
    ConversationFilterMode.UNREAD: ("未读", "unread"),
    ConversationFilterMode.READ: ("已读", "read"),
}


# 真机每轮 _read_page 读取约 3 秒；筛选面板展开后目标选项可能仍未渲染。
# 等待上限放大到约 10 秒，确保共享预算内至少能完成 2–3 次读取，而不是第一次读完就误判。
_FILTER_PANEL_WAIT_SECONDS = 10.0


_FILTER_PANEL_POLL_INTERVAL = 0.25


# 真机偶发“点击筛选后窗口内既无面板也无目标选项”，允许补点一次，最多两次点击打开。
_FILTER_OPEN_MAX_ATTEMPTS = 2


# 失败/恢复时用于关闭筛选面板的单次 BACK 超时：有界、best-effort，不占用后续轮询预算。
_FILTER_CLOSE_BACK_TIMEOUT_S = 5.0


# 点“确定”后列表可能仍停留在旧“全部”视口；最多补读两次确认应用后的内容，
# 仍矛盾时附带 filter_content_unconfirmed，由工作流保守标记覆盖未证明。
_FILTER_APPLY_MAX_READS = 3


_FILTER_APPLY_POLL_INTERVAL = 0.25


def _unique_control_point(xml: str, resource_id: str, expected_text: str) -> tuple[int, int] | None:
    """按唯一 resource-id 与标签定位当前页面控件中心。"""

    root = ET.fromstring(xml)
    matches = [
        node for node in root.iter()
        if _resource_suffix(node) == resource_id.casefold()
        and node.attrib.get("visible-to-user", "true").casefold() != "false"
        and node.attrib.get("text", "").strip() == expected_text
    ]
    if len(matches) != 1:
        return None
    bounds = _parse_bounds(matches[0].attrib.get("bounds"))
    if bounds is None:
        return None
    return (bounds[0] + bounds[2]) // 2, (bounds[1] + bounds[3]) // 2


def _option_node(root: ET.Element, label: str) -> tuple[ET.Element, ET.Element] | None:
    """返回筛选面板容器内唯一的可见消息状态选项及其文案节点。"""

    containers = [
        node for node in root.iter()
        if _resource_suffix(node) == "ll_filter_container"
    ]
    scopes = containers or [root]
    options: list[tuple[ET.Element, ET.Element]] = []
    for scope in scopes:
        for option in scope.iter():
            if _resource_suffix(option) != "ll_options":
                continue
            if option.attrib.get("visible-to-user", "true").casefold() == "false":
                continue
            names = [child for child in option.iter() if (
                _resource_suffix(child) == "tv_option_name"
                and child.attrib.get("visible-to-user", "true").casefold() != "false"
                and child.attrib.get("text", "").strip() == label
            )]
            if len(names) == 1:
                options.append((option, names[0]))
    return options[0] if len(options) == 1 else None


def _is_selected(root: ET.Element, node: ET.Element) -> bool:
    """仅接受筛选项或其父选项节点显式报告的 selected/checked 状态。"""

    parents = {child: parent for parent in root.iter() for child in parent}
    current: ET.Element | None = node
    while current is not None:
        if any(current.attrib.get(name, "").strip().casefold() in {"true", "1", "selected", "checked"}
               for name in ("selected", "checked")):
            return True
        if _resource_suffix(current) == "ll_filter_container":
            break
        current = parents.get(current)
    return False


def _tap_control(
    actions: BossActions,
    point: tuple[int, int],
    page: PageState,
    deadline: float,
    operation_id: str,
    *,
    effect: bool = False,
) -> None:
    """在当前画面范围内点击一个已由 XML 唯一定位的控件。"""

    try:
        size = actions.device.get_screen_size(
            timeout_s=_remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
        if not (0 <= point[0] < size.width and 0 <= point[1] < size.height):
            raise _error(actions, "target_out_of_bounds", operation_id, page, effect=effect)
        actions.device.tap(
            point[0], point[1],
            timeout_s=_remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
    except DeviceError as error:
        raise _error(actions, error.reason, operation_id, page, effect=effect, device_error=error) from error


def _filter_panel_absent(root: ET.Element) -> bool:
    """判断当前 XML 里没有已展开的筛选面板容器。"""

    return all(_resource_suffix(node) != "ll_filter_container" for node in root.iter())


def _wait_for_filter_option(
    actions: BossActions,
    target: str,
    deadline: float,
    operation_id: str,
) -> tuple[PageState, str | None, bool]:
    """在一次约 10 秒窗口内轮询，直到目标选项出现或窗口耗尽。"""

    poll_deadline = min(deadline, time.monotonic() + _FILTER_PANEL_WAIT_SECONDS)
    page, xml = _read_page(actions, deadline, operation_id)
    while True:
        # 只有目标选项真正出现才算打开成功；容器出现但选项未渲染时继续轮询。
        if page.kind != PageKind.MESSAGES or not xml:
            return page, xml, False
        if _option_node(ET.fromstring(xml), target) is not None:
            return page, xml, True
        wait = poll_deadline - time.monotonic()
        if wait <= 0:
            return page, xml, False
        time.sleep(min(_FILTER_PANEL_POLL_INTERVAL, wait))
        # 睡眠后窗口已耗尽就不再派发读取，避免用总预算做一次注定超时的读取。
        if poll_deadline - time.monotonic() <= 0:
            return page, xml, False
        page, xml = _read_page(actions, deadline, operation_id)


def _filter_retry_needed(page: PageState, xml: str | None) -> bool:
    """判断首次窗口未拿到目标选项后，是否还需要重读列表尝试补点。

    只有最近一次读取仍是消息列表、没有面板容器且顶部仍为“筛选”时才可能补点；
    面板已出现、已变“取消筛选”或页面无法确认时都不重复点击，按当前状态继续判断。
    """

    if page.kind != PageKind.MESSAGES or not xml:
        return False
    root = ET.fromstring(xml)
    if not _filter_panel_absent(root):
        return False
    return _unique_control_point(xml, "tv_filter", "筛选") is not None


def _retry_filter_point(
    actions: BossActions,
    deadline: float,
    operation_id: str,
) -> tuple[tuple[int, int] | None, PageState, str | None]:
    """重读列表确认仍为“筛选”且无面板时返回补点坐标；否则沿用当前状态。"""

    page, xml = _read_page(actions, deadline, operation_id)
    if page.kind != PageKind.MESSAGES or not xml:
        return None, page, xml
    if not _filter_panel_absent(ET.fromstring(xml)):
        return None, page, xml
    return _unique_control_point(xml, "tv_filter", "筛选"), page, xml


def _filter_open_summary(xml: str | None, target: str, attempts: int) -> dict[str, object]:
    """生成不含正文的筛选面板失败摘要，供 action parameters 与 trace 定位。"""

    if not xml:
        return {"panel_container": False, "node_count": 0,
                "has_target_option": False, "attempts": attempts}
    root = ET.fromstring(xml)
    nodes = list(root.iter())
    return {
        "panel_container": any(_resource_suffix(node) == "ll_filter_container" for node in nodes),
        "node_count": len(nodes),
        "has_target_option": _option_node(root, target) is not None,
        "attempts": attempts,
    }


def _filter_failure(
    actions: BossActions,
    reason: str,
    operation_id: str,
    page: PageState | None,
    summary: dict[str, object],
) -> BossActionError:
    """构造带脱敏面板摘要的错误，并把摘要写入动作 trace。"""

    error = _error(actions, reason, operation_id, page, effect=True)
    error.parameters = dict(summary)
    actions.device.trace.record(
        level="ERROR",
        operation_id=operation_id,
        operation="boss.set_conversation_filter",
        event="filter_diagnostics",
        parameters=dict(summary),
    )
    return error


def _abandon_filter_panel(
    actions: BossActions,
    page: PageState | None,
    known_xml: str | None,
    deadline: float,
    operation_id: str,
) -> None:
    """未点“确定”前失败时按一次 BACK 关面板，并重读确认回到未应用列表。

    只在最近一次读取确认面板已展开时才按 BACK，避免在普通列表误触返回；
    BACK 失败、前台已不是 BOSS、重读不是消息列表或筛选状态变化时不做进一步
    动作，由调用方保留原错误并标记可能副作用。
    """

    if page is not None and page.package is not None and page.package != actions.boss_package:
        return
    if known_xml is None:
        return
    try:
        known_root = ET.fromstring(known_xml)
    except ET.ParseError:
        return
    if _filter_panel_absent(known_root):
        return
    try:
        actions.device.press_key(
            DeviceKey.BACK,
            timeout_s=_FILTER_CLOSE_BACK_TIMEOUT_S,
            parent_operation_id=operation_id,
        )
    except DeviceError:
        return
    try:
        # 重读只用于确认面板已关闭；即使仍被遮挡也交由调用方保留原错误。
        _read_page(actions, deadline, operation_id)
    except (BossActionError, DeviceError):
        return


def _recover_cancel_control(
    actions: BossActions,
    page: PageState,
    xml: str,
    deadline: float,
    operation_id: str,
) -> tuple[tuple[int, int] | None, PageState, str | None]:
    """``tv_filter`` 缺失可能被筛选面板遮挡：下一层 BACK 后重读一次再定位。

    只在最近读取里确实存在面板容器时按 BACK，避免误关正常列表；重读仍找不到
    取消控件时返回 ``None`` 坐标，由调用方报稳定失败。
    """

    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return None, page, xml
    if _filter_panel_absent(root):
        return None, page, xml
    if page.package is not None and page.package != actions.boss_package:
        return None, page, xml
    try:
        actions.device.press_key(
            DeviceKey.BACK,
            timeout_s=_FILTER_CLOSE_BACK_TIMEOUT_S,
            parent_operation_id=operation_id,
        )
    except DeviceError:
        return None, page, xml
    try:
        new_page, new_xml = _read_page(actions, deadline, operation_id)
    except (BossActionError, DeviceError):
        return None, page, xml
    if new_page.kind != PageKind.MESSAGES or new_xml is None:
        return None, new_page, new_xml
    return _unique_control_point(new_xml, "tv_filter", "取消筛选"), new_page, new_xml


def _filter_content_contradicts(
    mode: ConversationFilterMode,
    listing: ListPage[ConversationSummary],
    before: ListPage[ConversationSummary] | None = None,
) -> bool:
    """核对应用后的列表内容是否仍像旧“全部”视口或与目标筛选语义冲突。"""

    items = tuple(getattr(listing, "items", ()) or ())
    if mode is ConversationFilterMode.UNREAD:
        if any(item.kind == ConversationKind.HR and item.unread is False for item in items):
            return True
        if before is not None and before.filter_active is not True and before is not listing:
            read_identities = {
                conversation_identity(item.ref)
                for item in before.items
                if item.kind == ConversationKind.HR and item.unread is False
            }
            current_identities = {
                conversation_identity(item.ref) for item in items
                if item.kind == ConversationKind.HR
            }
            return bool((read_identities - {None}) & (current_identities - {None}))
    elif mode is ConversationFilterMode.READ:
        if any(item.kind == ConversationKind.HR and item.unread is True for item in items):
            return True
        if before is not None and before.filter_active is not True and before is not listing:
            unread_identities = {
                conversation_identity(item.ref)
                for item in before.items
                if item.kind == ConversationKind.HR and item.unread is True
            }
            current_identities = {
                conversation_identity(item.ref) for item in items
                if item.kind == ConversationKind.HR
            }
            return bool((unread_identities - {None}) & (current_identities - {None}))
    return False


def set_conversation_filter(
    actions: BossActions,
    mode: ConversationFilterMode | str,
    *,
    deadline: float,
    operation_id: str,
    before: ListPage[ConversationSummary] | None = None,
) -> ListPage[ConversationSummary]:
    """核对前台后可复用列表 XML；打开筛选、选择状态、有界等待刷新并确认结果。"""

    try:
        enum_mode: ConversationFilterMode | None = ConversationFilterMode(mode)
    except (TypeError, ValueError):
        enum_mode = None
    if enum_mode is None:
        raise _error(actions, "filter_unavailable", operation_id, None)
    listing = None
    if (before is not None and before.page is not None
            and before.page.kind == PageKind.MESSAGES and before.ui_xml):
        try:
            foreground = actions.device.get_foreground_app(
                timeout_s=_remaining(actions, deadline, operation_id, before.page),
                parent_operation_id=operation_id,
            )
        except DeviceError:
            foreground = None
        if (foreground is not None and foreground.package == actions.boss_package
                and foreground.activity == before.page.activity):
            listing = before
    page, xml = (listing.page, listing.ui_xml) if listing is not None else _read_page(
        actions, deadline, operation_id,
    )
    _require_messages(actions, page, operation_id)
    if xml is None:
        raise _error(actions, "invalid_page", operation_id, page)
    target = _FILTER_LABELS[enum_mode][0]
    point = _unique_control_point(xml, "tv_filter", "筛选")
    if point is None:
        raise _error(actions, "target_unavailable", operation_id, page)
    _tap_control(actions, point, page, deadline, operation_id)
    attempts = 0
    has_option = False
    panel_page, panel_xml = page, xml
    confirmed = False
    try:
        while attempts < _FILTER_OPEN_MAX_ATTEMPTS:
            attempts += 1
            panel_page, panel_xml, has_option = _wait_for_filter_option(
                actions, target, deadline, operation_id,
            )
            if has_option or attempts >= _FILTER_OPEN_MAX_ATTEMPTS:
                break
            if not _filter_retry_needed(panel_page, panel_xml):
                # 面板已出现、已变“取消筛选”或页面无法确认：不再点击，按当前状态继续判断。
                break
            # 仍为“筛选”且无面板：重读列表确认状态后补点一次。
            retry_point, fresh_page, fresh_xml = _retry_filter_point(
                actions, deadline, operation_id,
            )
            if retry_point is None:
                panel_page, panel_xml = fresh_page, fresh_xml
                break
            _tap_control(actions, retry_point, fresh_page, deadline, operation_id)
        if panel_page.kind != PageKind.MESSAGES or panel_xml is None:
            summary = _filter_open_summary(panel_xml, target, attempts)
            raise _filter_failure(
                actions, "filter_panel_unconfirmed", operation_id, panel_page, summary,
            )
        panel_root = ET.fromstring(panel_xml)
        option = _option_node(panel_root, target)
        if option is None:
            summary = _filter_open_summary(panel_xml, target, attempts)
            raise _filter_failure(
                actions, "filter_option_unavailable", operation_id, panel_page, summary,
            )
        option_node, label_node = option
        if not _is_selected(panel_root, option_node):
            option_bounds = _parse_bounds(option_node.attrib.get("bounds"))
            option_bounds = option_bounds or _parse_bounds(label_node.attrib.get("bounds"))
            if option_bounds is None:
                raise _error(actions, "filter_option_unavailable", operation_id, panel_page, effect=True)
            option_point = ((option_bounds[0] + option_bounds[2]) // 2,
                            (option_bounds[1] + option_bounds[3]) // 2)
            _tap_control(actions, option_point, panel_page, deadline, operation_id)
            panel_page, panel_xml = _read_page(actions, deadline, operation_id)
            if panel_page.kind != PageKind.MESSAGES or panel_xml is None:
                raise _error(actions, "filter_selection_unconfirmed", operation_id, panel_page, effect=True)
            panel_root = ET.fromstring(panel_xml)
            option = _option_node(panel_root, target)
            if option is None or not _is_selected(panel_root, option[0]):
                raise _error(actions, "filter_selection_unconfirmed", operation_id, panel_page, effect=True)
        confirm = _unique_control_point(panel_xml, "btn_confirm", "确定")
        if confirm is None:
            raise _error(actions, "filter_confirm_unavailable", operation_id, panel_page, effect=True)
        # 从这里开始视为已进入“确定”阶段：此后任何失败都不再按 BACK。
        confirmed = True
        _tap_control(actions, confirm, panel_page, deadline, operation_id, effect=True)
    except BossActionError as error:
        error.page = error.page or panel_page
        if not confirmed:
            # 已经点过“筛选”，失败前先尽量关掉面板；无论 BACK 是否成功都保留可能副作用。
            _abandon_filter_panel(actions, error.page, panel_xml, deadline, operation_id)
        error.effect_may_have_occurred = True
        raise
    result: ListPage[ConversationSummary] | None = None
    content_unconfirmed = False
    for attempt in range(_FILTER_APPLY_MAX_READS):
        try:
            result = _read_list_snapshot(
                actions, deadline, operation_id, filter_source=enum_mode.value,
            )
        except BossActionError as error:
            error.effect_may_have_occurred = True
            raise
        if result.filter_active is not True:
            content_unconfirmed = False
        elif _filter_content_contradicts(enum_mode, result, before):
            content_unconfirmed = True
        else:
            content_unconfirmed = False
            break
        if attempt + 1 >= _FILTER_APPLY_MAX_READS:
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(_FILTER_APPLY_POLL_INTERVAL, remaining))
    assert result is not None
    if result.filter_active is not True:
        raise _error(actions, "filter_application_unconfirmed", operation_id, result.page, effect=True)
    actions._conversation_filter_source = enum_mode.value
    evidence = [
        "filter_option_selected", "filter_confirm_clicked", "filter_applied_cancel_control",
    ]
    if content_unconfirmed:
        evidence.append("filter_content_unconfirmed")
    return replace(
        result,
        filter_mode=enum_mode.value,
        status_evidence=result.status_evidence + tuple(evidence),
        page=result.page,
    )


def restore_conversation_filter(
    actions: BossActions,
    *,
    original_active: bool,
    deadline: float,
    operation_id: str,
    before: ListPage[ConversationSummary] | None = None,
) -> ListPage[ConversationSummary]:
    """恢复原筛选状态；核对前台后复用列表证据，取消后仍新读列表验证。"""

    listing = None
    if (before is not None and before.page is not None
            and before.page.kind == PageKind.MESSAGES and before.ui_xml):
        try:
            foreground = actions.device.get_foreground_app(
                timeout_s=_remaining(actions, deadline, operation_id, before.page),
                parent_operation_id=operation_id,
            )
        except DeviceError:
            foreground = None
        if (foreground is not None and foreground.package == actions.boss_package
                and foreground.activity == before.page.activity):
            listing = before
    if listing is None:
        listing = _read_list_snapshot(actions, deadline, operation_id)
    if original_active:
        if listing.filter_active is not True:
            raise _error(actions, "filter_original_state_changed", operation_id, listing.page)
        actions._conversation_filter_source = listing.filter_source
        return replace(listing, status_evidence=listing.status_evidence + ("original_filter_preserved",))
    if listing.filter_active is False:
        actions._conversation_filter_source = "unfiltered"
        return replace(
            listing, filter_mode="all", filter_source="unfiltered",
            status_evidence=listing.status_evidence + ("original_unfiltered_state_restored",),
        )
    page, xml = listing.page, listing.ui_xml
    try:
        point = _unique_control_point(xml, "tv_filter", "取消筛选") if xml else None
    except ET.ParseError:
        point = None
    if point is None:
        page, xml = _read_page(actions, deadline, operation_id)
        _require_messages(actions, page, operation_id)
        if xml is None:
            raise _error(actions, "invalid_page", operation_id, page)
        point = _unique_control_point(xml, "tv_filter", "取消筛选")
    if point is None:
        # 取消控件可能被仍展开的筛选面板遮挡：下一层 BACK 后重读一次再定位。
        point, page, xml = _recover_cancel_control(
            actions, page, xml, deadline, operation_id,
        )
    if point is None:
        raise _error(actions, "filter_cancel_control_unavailable", operation_id, page)
    _tap_control(actions, point, page, deadline, operation_id, effect=True)
    try:
        restored = _read_list_snapshot(
            actions, deadline, operation_id, filter_source="unfiltered",
            include_screenshot=False,
        )
    except BossActionError as error:
        error.effect_may_have_occurred = True
        raise
    if restored.filter_active is not False:
        raise _error(actions, "filter_restore_unconfirmed", operation_id, restored.page, effect=True)
    actions._conversation_filter_source = "unfiltered"
    return replace(
        restored, filter_mode="all", filter_source="unfiltered",
        status_evidence=restored.status_evidence + (
            "filter_cancelled_once", "original_unfiltered_state_restored",
        ),
    )
