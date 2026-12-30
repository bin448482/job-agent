"""提供消息动作共享的页面读取、错误构造、列表快照与滚动原语。"""

from __future__ import annotations

import struct
import xml.etree.ElementTree as ET
import zlib
from typing import TYPE_CHECKING

from actions.device.interface import DeviceError

from .. import navigation
from .._xml import _parse_bounds, _tree
from ..types import (
    BossActionError, ListPage, PageKind, PageState,
    validate_swipe_direction, validate_swipe_duration_ms,
    validate_swipe_fraction,
)
from .list_parser import _list_page
from .models import ConversationSummary
from .png import _decode_png

if TYPE_CHECKING:
    from ..actions import BossActions


def _remaining(actions: BossActions, deadline: float, operation_id: str, page: PageState | None) -> float:
    """返回共享操作预算的剩余时间，耗尽时不再派发设备动作。"""

    return navigation._remaining_timeout(actions, deadline, operation_id, page)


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

    return navigation._action_error(
        actions, reason, operation_id, page,
        effect_may_have_occurred=effect, device_error=device_error,
    )


def _read_page(
    actions: BossActions, deadline: float, operation_id: str
) -> tuple[PageState, str | None]:
    """通过既有 navigation helper 读取当前页面和 XML。"""

    try:
        return navigation._read_page(actions, deadline=deadline, operation_id=operation_id)
    except DeviceError as error:
        raise _error(actions, error.reason, operation_id, None, device_error=error) from error


def _require_messages(
    actions: BossActions, page: PageState, operation_id: str
) -> None:
    """要求当前页面是已识别的消息列表。"""

    if page.kind != PageKind.MESSAGES:
        raise _error(actions, "unsupported_page", operation_id, page)


def _reusable_list_snapshot(
    actions: BossActions,
    before: tuple[PageState, str | None] | None,
    *,
    deadline: float,
    operation_id: str,
) -> tuple[PageState, str] | None:
    """核对前台包与 Activity 后复用调用方刚读到的列表 XML；任一不符返回 None。

    仅接受消息列表页、BOSS 包且非空 XML；通过一次前台读取核对包名与 Activity
    仍与 ``before`` 一致，并用最新 XML 重新分类确认仍是消息列表。不读取整页、
    不声称 XML 在核对后仍新鲜；不满足时由调用方回退完整读取。
    """

    if not (isinstance(before, tuple) and len(before) == 2):
        return None
    page, xml = before
    if (
        not isinstance(page, PageState)
        or page.kind != PageKind.MESSAGES
        or page.package != actions.boss_package
        or not isinstance(xml, str)
        or not xml.strip()
    ):
        return None
    try:
        foreground = actions.device.get_foreground_app(
            timeout_s=_remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
    except DeviceError:
        return None
    if (
        foreground.package != actions.boss_package
        or foreground.activity != page.activity
    ):
        return None
    try:
        classified = navigation._classify_ui(
            foreground.package, foreground.activity, xml,
            boss_package=actions.boss_package,
        )
    except ValueError:
        return None
    if classified.kind != PageKind.MESSAGES:
        return None
    return page, xml


def _screenshot_pairs_with_xml(xml: str, screenshot: bytes) -> bool:
    """判断新鲜截图能否与列表 XML 配对；格式或尺寸不符时返回 False。"""

    try:
        frame = _decode_png(screenshot)
        root, _, _ = _tree(xml)
    except (ValueError, zlib.error, struct.error, ET.ParseError):
        return False
    root_bounds = _parse_bounds(root.attrib.get("bounds"))
    if root_bounds is None:
        root_bounds = next((
            _parse_bounds(node.attrib.get("bounds")) for node in root.iter()
            if _parse_bounds(node.attrib.get("bounds")) == (0, 0, frame.width, frame.height)
        ), None)
    return root_bounds is None or root_bounds == (0, 0, frame.width, frame.height)


def _read_list_snapshot(
    actions: BossActions,
    deadline: float,
    operation_id: str,
    *,
    filter_source: str | None = None,
    include_screenshot: bool = True,
    before: tuple[PageState, str | None] | None = None,
) -> ListPage[ConversationSummary]:
    """读取相邻时刻的列表 XML 与截图；截图失败只使视觉未读证据变 unknown。

    ``include_screenshot=False`` 时跳过截图读取，未读视觉证据按既有“截图不可用”
    路径降级为 ``screenshot_skipped``，仅列表结构与身份可用。``before`` 可选传入
    刚返回列表时读到的页面与 XML：核对前台包与 Activity 后复用该 XML，仍重新
    截图并按配对条件校验；缺失、类型不符、前台/页面变化、截图或配对失败一律
    回退完整读取，绝不复用陈旧截图。
    """

    reused = _reusable_list_snapshot(
        actions, before, deadline=deadline, operation_id=operation_id,
    )
    if reused is not None:
        page, xml = reused
        if include_screenshot:
            try:
                screenshot = actions.device.screenshot(
                    timeout_s=_remaining(actions, deadline, operation_id, page),
                    parent_operation_id=operation_id,
                )
            except DeviceError:
                screenshot = None
            if screenshot is not None and _screenshot_pairs_with_xml(xml, screenshot):
                return _list_page(
                    page, xml, screenshot=screenshot,
                    filter_source=filter_source,
                )
        else:
            return _list_page(
                page, xml, screenshot=None, screenshot_issue="screenshot_skipped",
                filter_source=filter_source,
            )
    page, xml = _read_page(actions, deadline, operation_id)
    _require_messages(actions, page, operation_id)
    if xml is None:
        raise _error(actions, "invalid_page", operation_id, page)
    screenshot: bytes | None = None
    screenshot_issue: str | None = None
    if include_screenshot:
        try:
            screenshot = actions.device.screenshot(
                timeout_s=_remaining(actions, deadline, operation_id, page),
                parent_operation_id=operation_id,
            )
        except DeviceError:
            screenshot_issue = "screenshot_read_failed"
    else:
        screenshot_issue = "screenshot_skipped"
    return _list_page(
        page, xml, screenshot=screenshot, screenshot_issue=screenshot_issue,
        filter_source=filter_source,
    )


def _swipe(
    actions: BossActions,
    page: PageState,
    *,
    direction: str,
    deadline: float,
    operation_id: str,
    swipe_fraction: float | None = None,
    swipe_duration_ms: int | None = None,
    gesture_bounds: tuple[int, int, int, int] | None = None,
    gesture_variant: int = 0,
) -> None:
    """按内容方向滚动：down 浏览下方内容（手势上滑），up 浏览上方内容。

    ``swipe_fraction`` 为可选手势纵向跨度占屏幕高度比例（0.1–0.5），以屏幕
    中心对称缩放；未指定时保持既有 25%–75% 跨度。清理跨屏连续性遍历用更小
    跨度以保留相邻视口重叠，既有调用默认行为不变。``swipe_duration_ms`` 为
    可选手势时长（100–2000 毫秒整数），更慢的拖动可减少惯性跳屏并保留相邻
    视口重叠；未指定时保持既有 300/800 毫秒默认。``gesture_bounds`` 可选限定
    手势落点区域（聊天消息视口），避免滚到输入法键盘区域；缺失或覆盖全屏时
    保持原全屏坐标算法。``gesture_variant`` 为聊天历史扫描在视口未移动时的
    有界换点重试：0 为居中，1/2 依次改用视口左右边缘与偏下/偏上小步跨度，
    避开大卡片等吞掉手势的落点；默认 0 坐标与既有行为完全一致。
    """

    validate_swipe_direction(direction)
    validate_swipe_fraction(swipe_fraction)
    validate_swipe_duration_ms(swipe_duration_ms)
    try:
        size = actions.device.get_screen_size(
            timeout_s=_remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
        bounded = gesture_bounds is not None and (
            gesture_bounds[0] > 0 or gesture_bounds[1] > 0
            or gesture_bounds[2] < size.width or gesture_bounds[3] < size.height
        )
        if bounded:
            assert gesture_bounds is not None
            left = max(0, gesture_bounds[0])
            top_bound = max(0, gesture_bounds[1])
            right = min(size.width, gesture_bounds[2])
            bottom_bound = min(size.height, gesture_bounds[3])
            if left >= right or bottom_bound - top_bound < 2:
                left, top_bound, right, bottom_bound = 0, 0, size.width, size.height
                bounded = False
        if not bounded:
            left, top_bound, right, bottom_bound = 0, 0, size.width, size.height
        region_width = right - left
        region_height = bottom_bound - top_bound
        if gesture_variant == 1:
            x = left + max(1, region_width // 20)
        elif gesture_variant >= 2:
            x = right - max(2, region_width // 20)
        else:
            x = left + region_width // 2
        x = max(left, min(x, max(left, right - 1)))
        if swipe_fraction is None:
            if gesture_variant == 0:
                if bounded:
                    top = top_bound + max(1, int(region_height * 0.25))
                    bottom = top_bound + max(2, int(region_height * 0.75))
                else:
                    top = max(1, int(size.height * 0.25))
                    bottom = max(top + 1, int(size.height * 0.75))
            else:
                top = top_bound + max(1, int(region_height * 0.25))
                bottom = top_bound + max(2, int(region_height * 0.75))
        else:
            span = max(1, int(region_height * swipe_fraction))
            centered = top_bound + max(0, (region_height - span) // 2)
            if gesture_variant == 1:
                top = centered + max(1, region_height // 8)
            elif gesture_variant >= 2:
                top = centered - max(1, region_height // 8)
            else:
                top = centered
            bottom = top + span
        top = max(top_bound, min(top, bottom_bound - 2))
        bottom = max(top + 1, min(bottom, bottom_bound - 1))
        # 内容向下/后续：手指上滑；内容向上/较早：手指下滑。
        y1, y2 = (bottom, top) if direction == "down" else (top, bottom)
        duration_ms = (
            swipe_duration_ms
            if swipe_duration_ms is not None
            else (800 if page.kind == PageKind.MESSAGES else 300)
        )
        actions.device.swipe(
            x, y1, x, y2, duration_ms,
            timeout_s=_remaining(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
    except DeviceError as error:
        raise _error(actions, error.reason, operation_id, page, device_error=error) from error
