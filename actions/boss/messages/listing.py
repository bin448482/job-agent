"""读取会话列表视口并按方向滚动列表。"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from actions.device.interface import DeviceError

from ..types import BossActionError, ListPage, PageKind, PageState
from .identity import _conversation_overlap
from .list_parser import _list_page
from .models import ConversationSummary
from .runtime import (
    _error, _read_list_snapshot, _read_page, _remaining, _swipe,
)

if TYPE_CHECKING:
    from ..actions import BossActions


def read_conversation_list(
    actions: BossActions,
    *,
    deadline: float,
    operation_id: str,
    include_screenshot: bool = True,
    before: tuple[PageState, str | None] | None = None,
) -> ListPage[ConversationSummary]:
    """成对读取当前列表 XML/截图，并保留实际筛选来源。

    ``include_screenshot=False`` 时跳过截图读取，只返回列表结构与身份，未读视觉
    证据降级为 ``screenshot_skipped``；默认保持成对读取行为不变。``before`` 可选
    传入刚返回列表时读到的页面与 XML，核对前台后复用 XML 并用新鲜截图完成配对；
    任一守卫不满足即回退完整读取。
    """

    return _read_list_snapshot(
        actions, deadline, operation_id,
        filter_source=getattr(actions, "_conversation_filter_source", None),
        include_screenshot=include_screenshot,
        before=before,
    )


def scroll_conversations(
    actions: BossActions,
    direction: str,
    *,
    deadline: float,
    operation_id: str,
    before: ListPage[ConversationSummary] | None = None,
    swipe_count: int = 1,
    swipe_fraction: float | None = None,
) -> ListPage[ConversationSummary]:
    """按内容方向滚动会话列表并读取最终视口；down 表示浏览下方（较新）内容。

    ``swipe_count`` 必须为 1 到 4 的整数（默认 1，保持既有单次滚动行为）：
    连续执行该次数的手势后只读取一个最终视口，不逐次读取中间视口，供清理
    批次快速归位最旧端时有界批量上滑。``swipe_fraction`` 为 0.1–0.5 的手势
    跨度比例，用于清理跨屏连续性遍历的小步滚动；未传保持既有 25%–75% 手势。
    传入 ``before``（刚消费的当前视口）时跳过滚动前的重新读取，直接用其计算
    changed/overlap/filter_source；调用方须保证 ``before`` 的 filter_source 与
    filter_active 仍与当前屏幕一致。未传时行为与现行完全一致（先重新读取）。
    """

    if direction not in {"up", "down"}:
        raise ValueError("direction must be up or down")
    if type(swipe_count) is not int or not 1 <= swipe_count <= 4:
        raise ValueError("swipe_count must be an integer between 1 and 4")
    if swipe_fraction is not None and (
        isinstance(swipe_fraction, bool)
        or not isinstance(swipe_fraction, (int, float))
        or not 0.1 <= swipe_fraction <= 0.5
    ):
        raise ValueError("swipe_fraction must be between 0.1 and 0.5")
    if before is None:
        before = _read_list_snapshot(
            actions, deadline, operation_id,
            filter_source=getattr(actions, "_conversation_filter_source", None),
        )
    page = before.page
    assert page is not None
    for _ in range(swipe_count):
        _swipe(
            actions, page, direction=direction, deadline=deadline,
            operation_id=operation_id, swipe_fraction=swipe_fraction,
        )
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
    screenshot: bytes | None = None
    screenshot_issue: str | None = None
    try:
        screenshot = actions.device.screenshot(
            timeout_s=_remaining(actions, deadline, operation_id, new_page),
            parent_operation_id=operation_id,
        )
    except DeviceError:
        screenshot_issue = "screenshot_read_failed"
    after = _list_page(
        new_page, xml, screenshot=screenshot, screenshot_issue=screenshot_issue,
        filter_source=before.filter_source,
    )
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
