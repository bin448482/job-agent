"""共享 BOSS 页面识别与导航 helper，按 B0 合同统一接收总预算和父操作 ID。"""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from typing import TYPE_CHECKING

from device.interface import DeviceError, DeviceKey

from .types import BossActionError, JobsSource, NavigationTarget, PageKind, PageState

if TYPE_CHECKING:
    from .actions import BossActions


BOSS_PACKAGE = "com.hpbr.bosszhipin"
_SALARY = re.compile(r"\d+(?:\.\d+)?\s*(?:-|~|至)\s*\d+(?:\.\d+)?\s*[kKwW万]")
_LOGIN_LABELS = {"登录", "登录/注册", "手机号登录", "验证码登录", "微信登录"}


def _remaining_timeout(
    actions: BossActions,
    deadline: float,
    operation_id: str,
    page: PageState | None,
) -> float:
    """返回共享截止时间的剩余秒数，耗尽时停止派发后续设备动作。"""

    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise BossActionError(
            reason="timeout",
            page=page,
            trace_id=actions.device.trace.trace_id,
            operation_id=operation_id,
        )
    return remaining


def _classify_ui(
    foreground_package: str,
    foreground_activity: str | None,
    ui_xml: str,
    *,
    boss_package: str = BOSS_PACKAGE,
) -> PageState:
    """根据合成可见 UI 标记保守识别页面，不保留页面正文或职位文本。"""

    if foreground_package != boss_package:
        return PageState(
            kind=PageKind.UNKNOWN,
            package=foreground_package,
            activity=foreground_activity,
            markers=("outside_boss",),
        )
    try:
        root = ET.fromstring(ui_xml)
    except ET.ParseError as error:
        raise ValueError("invalid UI hierarchy") from error

    text_values: list[str] = []
    resource_values: list[str] = []
    resource_suffixes: set[str] = set()
    edit_field = False
    for node in root.iter():
        for name in ("text", "content-desc"):
            value = node.attrib.get(name, "").strip()
            if value:
                text_values.append(value)
        resource = node.attrib.get("resource-id", "").casefold()
        if resource:
            resource_values.append(resource)
            resource_suffixes.add(resource.rsplit("/", 1)[-1])
        class_name = node.attrib.get("class", "").casefold()
        if "edittext" in class_name or "edit_text" in resource:
            edit_field = True

    text = " ".join(text_values).casefold()
    resources = " ".join(resource_values)
    # 会话列表行以 tv_name + tv_time_v2/tv_msg 识别；筛选面板未展开时看不到“未读/已读”。
    message_rows = "recyclerview" in resources and "tv_name" in resource_suffixes and (
        "tv_time_v2" in resource_suffixes or "tv_msg" in resource_suffixes
    )
    if any(value.casefold() in _LOGIN_LABELS for value in text_values) or "login" in resources:
        return PageState(PageKind.LOGIN, foreground_package, foreground_activity, ("login_marker",))
    if "dialog" in resources:
        return PageState(PageKind.DIALOG, foreground_package, foreground_activity, ("dialog_resource",))
    if foreground_activity and foreground_activity.endswith("ChatRoomActivity"):
        return PageState(PageKind.CHAT, foreground_package, foreground_activity, ("chat_activity",))
    if foreground_activity and foreground_activity.endswith("BossJobPagerActivity"):
        return PageState(PageKind.JOB_DETAIL, foreground_package, foreground_activity, ("job_pager_activity",))
    if message_rows:
        return PageState(PageKind.MESSAGES, foreground_package, foreground_activity, ("message_rows",))
    # 聊天页还要求消息气泡或“发送”控件；列表里的“已发送”预览文字不算。
    send_control = "发送" in text_values
    chat_bubbles = "tv_content_text" in resource_suffixes
    if edit_field and (send_control or chat_bubbles) and (
        chat_bubbles or "聊天" in text
    ):
        return PageState(PageKind.CHAT, foreground_package, foreground_activity, ("chat_controls",))
    if "职位描述" in text or (
        any(label in text for label in ("任职要求", "岗位职责"))
        and any(label in text for label in ("立即沟通", "继续沟通"))
    ):
        return PageState(PageKind.JOB_DETAIL, foreground_package, foreground_activity, ("job_detail_marker",))
    message_filters = all(label in text for label in ("全部", "未读", "已读"))
    if message_filters:
        return PageState(PageKind.MESSAGES, foreground_package, foreground_activity, ("message_filters",))
    if "推荐" in text and _SALARY.search(text):
        return PageState(
            PageKind.JOBS,
            foreground_package,
            foreground_activity,
            ("recommended_job_cards",),
            JobsSource.RECOMMENDED,
        )
    if "主页" in text and "职位" in text and "消息" in text:
        return PageState(PageKind.HOME, foreground_package, foreground_activity, ("home_navigation",))
    return PageState(PageKind.UNKNOWN, foreground_package, foreground_activity)


def inspect_page(
    actions: BossActions,
    *,
    deadline: float,
    operation_id: str,
) -> PageState:
    """读取前台与 UI 并返回页面类别；设备读取均关联同一个业务操作。"""

    return _read_page(actions, deadline=deadline, operation_id=operation_id)[0]


def _read_page(
    actions: BossActions,
    *,
    deadline: float,
    operation_id: str,
) -> tuple[PageState, str | None]:
    """在一个剩余预算内读取实际页面和对应 UI 层级。"""

    timeout_s = _remaining_timeout(actions, deadline, operation_id, None)
    foreground = actions.device.get_foreground_app(
        timeout_s=timeout_s,
        parent_operation_id=operation_id,
    )
    if foreground.package != actions.boss_package:
        return (
            PageState(
                kind=PageKind.UNKNOWN,
                package=foreground.package,
                activity=foreground.activity,
                markers=("outside_boss",),
            ),
            None,
        )
    timeout_s = _remaining_timeout(actions, deadline, operation_id, None)
    ui_xml = actions.device.dump_ui(timeout_s=timeout_s, parent_operation_id=operation_id)
    try:
        return _classify_ui(
            foreground.package,
            foreground.activity,
            ui_xml,
            boss_package=actions.boss_package,
        ), ui_xml
    except ValueError as error:
        raise BossActionError(
            reason="invalid_page",
            page=PageState(PageKind.UNKNOWN, foreground.package, foreground.activity),
            trace_id=actions.device.trace.trace_id,
            operation_id=operation_id,
        ) from error


def _action_error(
    actions: BossActions,
    reason: str,
    operation_id: str,
    page: PageState | None,
    *,
    effect_may_have_occurred: bool = False,
    device_error: DeviceError | None = None,
) -> BossActionError:
    """用最近一次可确认页面和设备错误构造关联动作异常。"""

    return BossActionError(
        reason=reason,
        page=page,
        trace_id=actions.device.trace.trace_id,
        operation_id=operation_id,
        effect_may_have_occurred=effect_may_have_occurred or bool(
            device_error and device_error.effect_may_have_occurred
        ),
        device_operation_id=device_error.operation_id if device_error is not None else None,
    )


def _read_after_effect(
    actions: BossActions,
    *,
    deadline: float,
    operation_id: str,
    previous_page: PageState,
    wait_s: float | None = None,
) -> tuple[PageState, str | None]:
    """只重读页面直到可见状态变化、达到可选等待上限或共享预算耗尽，不重复派发动作。"""

    wait_started = time.monotonic()
    while True:
        try:
            page, ui_xml = _read_page(actions, deadline=deadline, operation_id=operation_id)
        except BossActionError as error:
            error.page = error.page or previous_page
            error.effect_may_have_occurred = True
            raise
        except DeviceError as error:
            raise _action_error(
                actions,
                error.reason,
                operation_id,
                previous_page,
                effect_may_have_occurred=True,
                device_error=error,
            ) from error
        if page != previous_page:
            return page, ui_xml
        if wait_s is not None and time.monotonic() - wait_started >= wait_s:
            return page, ui_xml
        try:
            remaining = _remaining_timeout(actions, deadline, operation_id, previous_page)
        except BossActionError as error:
            error.effect_may_have_occurred = True
            raise
        time.sleep(min(0.1, remaining))


def _tap_points(ui_xml: str, label: str) -> tuple[tuple[int, int], ...]:
    """从新读取的层级中收集精确标签对应的唯一可点击边界中心。"""

    try:
        root = ET.fromstring(ui_xml)
    except ET.ParseError:
        return ()
    parents = {child: parent for parent in root.iter() for child in parent}
    candidates: set[tuple[int, int, int, int]] = set()
    for node in root.iter():
        if label not in (node.attrib.get("text", "").strip(), node.attrib.get("content-desc", "").strip()):
            continue
        current = node
        while current is not None:
            if current.attrib.get("clickable", "").casefold() == "true":
                match = re.fullmatch(
                    r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]",
                    current.attrib.get("bounds", ""),
                )
                if match:
                    bounds = tuple(int(value) for value in match.groups())
                    if bounds[0] < bounds[2] and bounds[1] < bounds[3]:
                        candidates.add(bounds)
                        break
            current = parents.get(current)
    return tuple(
        ((left + right) // 2, (top + bottom) // 2)
        for left, top, right, bottom in sorted(candidates)
    )


def _navigate_tab(
    actions: BossActions,
    page: PageState,
    ui_xml: str,
    target: NavigationTarget,
    *,
    deadline: float,
    operation_id: str,
    earlier_effect: bool = False,
) -> PageState:
    """按最新 UI 层级定位底部列表入口，点击后重新读取并验证页面。"""

    if page.kind not in (PageKind.HOME, PageKind.JOBS, PageKind.MESSAGES):
        raise _action_error(actions, "unsupported_page", operation_id, page,
                            effect_may_have_occurred=earlier_effect)
    label = "职位" if target == NavigationTarget.JOBS else "消息"
    points = _tap_points(ui_xml, label)
    if not points:
        raise _action_error(actions, "target_unavailable", operation_id, page,
                            effect_may_have_occurred=earlier_effect)
    if len(points) > 1:
        raise _action_error(actions, "target_ambiguous", operation_id, page,
                            effect_may_have_occurred=earlier_effect)
    point = points[0]
    timeout_s = _remaining_timeout(actions, deadline, operation_id, page)
    try:
        screen_size = actions.device.get_screen_size(
            timeout_s=timeout_s,
            parent_operation_id=operation_id,
        )
    except DeviceError as error:
        raise _action_error(actions, error.reason, operation_id, page,
                            effect_may_have_occurred=earlier_effect, device_error=error) from error
    if not (0 <= point[0] < screen_size.width and 0 <= point[1] < screen_size.height):
        raise _action_error(actions, "target_out_of_bounds", operation_id, page,
                            effect_may_have_occurred=earlier_effect)
    timeout_s = _remaining_timeout(actions, deadline, operation_id, page)
    try:
        actions.device.tap(
            point[0],
            point[1],
            timeout_s=timeout_s,
            parent_operation_id=operation_id,
        )
    except DeviceError as error:
        raise _action_error(actions, error.reason, operation_id, page,
                            effect_may_have_occurred=earlier_effect, device_error=error) from error
    new_page, new_xml = _read_after_effect(
        actions,
        deadline=deadline,
        operation_id=operation_id,
        previous_page=page,
        wait_s=3.0,
    )
    expected = PageKind.JOBS if target == NavigationTarget.JOBS else PageKind.MESSAGES
    if new_page.kind != expected:
        # 真机上偶发点击被页面过渡吞掉：重新读取层级后只补一次同样的导航点击。
        current_page, current_xml = _read_page(
            actions, deadline=deadline, operation_id=operation_id
        )
        retry_points = _tap_points(current_xml, label) if current_xml is not None else ()
        if len(retry_points) == 1:
            retry_point = retry_points[0]
            retry_timeout = _remaining_timeout(actions, deadline, operation_id, current_page)
            try:
                actions.device.tap(
                    retry_point[0],
                    retry_point[1],
                    timeout_s=retry_timeout,
                    parent_operation_id=operation_id,
                )
            except DeviceError as error:
                raise _action_error(actions, error.reason, operation_id, current_page,
                                    effect_may_have_occurred=True, device_error=error) from error
            new_page, _ = _read_after_effect(
                actions,
                deadline=deadline,
                operation_id=operation_id,
                previous_page=current_page,
            )
    if new_page.kind != expected:
        raise _action_error(actions, "navigation_not_confirmed", operation_id, new_page,
                            effect_may_have_occurred=True)
    return new_page


def _back_once(
    actions: BossActions,
    page: PageState,
    *,
    deadline: float,
    operation_id: str,
) -> tuple[PageState, str | None]:
    """对已识别详情或聊天发送一次 BACK，并立即按变化后的页面重定位。"""

    timeout_s = _remaining_timeout(actions, deadline, operation_id, page)
    try:
        actions.device.press_key(
            DeviceKey.BACK,
            timeout_s=timeout_s,
            parent_operation_id=operation_id,
        )
    except DeviceError as error:
        raise _action_error(actions, error.reason, operation_id, page,
                            device_error=error) from error
    new_page, ui_xml = _read_after_effect(
        actions,
        deadline=deadline,
        operation_id=operation_id,
        previous_page=page,
    )
    if new_page.kind == page.kind:
        raise _action_error(actions, "navigation_not_confirmed", operation_id, new_page,
                            effect_may_have_occurred=True)
    return new_page, ui_xml


def _navigate_to_list(
    actions: BossActions,
    page: PageState,
    ui_xml: str | None,
    target: NavigationTarget,
    *,
    deadline: float,
    operation_id: str,
    earlier_effect: bool = False,
) -> PageState:
    """从可识别列表或主导航进入目标列表；必要时只回退一次并验证。"""

    expected = PageKind.JOBS if target == NavigationTarget.JOBS else PageKind.MESSAGES
    if page.kind == expected:
        return page
    if page.kind in (PageKind.CHAT, PageKind.JOB_DETAIL):
        prior_kind = page.kind
        page, ui_xml = _back_once(
            actions,
            page,
            deadline=deadline,
            operation_id=operation_id,
        )
        earlier_effect = True
        if page.kind == expected:
            return page
        if page.kind == prior_kind:
            raise _action_error(actions, "navigation_not_confirmed", operation_id, page,
                                effect_may_have_occurred=True)
    if ui_xml is None:
        raise _action_error(actions, "unknown_page", operation_id, page,
                            effect_may_have_occurred=earlier_effect)
    return _navigate_tab(
        actions,
        page,
        ui_xml,
        target,
        deadline=deadline,
        operation_id=operation_id,
        earlier_effect=earlier_effect,
    )


def enter_app(actions: BossActions, *, deadline: float, operation_id: str) -> PageState:
    """必要时启动 BOSS，并返回重新读取到的实际页面。"""

    page, _ = _read_page(actions, deadline=deadline, operation_id=operation_id)
    if page.package == actions.boss_package:
        return page
    timeout_s = _remaining_timeout(actions, deadline, operation_id, page)
    try:
        actions.device.launch_app(
            actions.boss_package,
            timeout_s=timeout_s,
            parent_operation_id=operation_id,
        )
    except DeviceError as error:
        raise _action_error(actions, error.reason, operation_id, page,
                            device_error=error) from error
    new_page, _ = _read_after_effect(
        actions,
        deadline=deadline,
        operation_id=operation_id,
        previous_page=page,
    )
    if new_page.package != actions.boss_package:
        raise _action_error(actions, "launch_not_confirmed", operation_id, new_page,
                            effect_may_have_occurred=True)
    return new_page


def open_messages(actions: BossActions, *, deadline: float, operation_id: str) -> PageState:
    """从已识别页面进入消息列表；详情/聊天只回退一次后重新定位。"""

    page, ui_xml = _read_page(actions, deadline=deadline, operation_id=operation_id)
    return _navigate_to_list(
        actions,
        page,
        ui_xml,
        NavigationTarget.MESSAGES,
        deadline=deadline,
        operation_id=operation_id,
    )


def open_jobs(
    actions: BossActions,
    source: JobsSource | str,
    *,
    deadline: float,
    operation_id: str,
) -> PageState:
    """只支持可明确识别的推荐职位列表，其他来源保持未验证。"""

    page, ui_xml = _read_page(actions, deadline=deadline, operation_id=operation_id)
    if source != JobsSource.RECOMMENDED and source != JobsSource.RECOMMENDED.value:
        raise _action_error(actions, "source_unverified", operation_id, page)
    page = _navigate_to_list(
        actions,
        page,
        ui_xml,
        NavigationTarget.JOBS,
        deadline=deadline,
        operation_id=operation_id,
    )
    if page.source != JobsSource.RECOMMENDED:
        raise _action_error(actions, "source_unverified", operation_id, page)
    return page


def return_to(
    actions: BossActions,
    target: NavigationTarget | str,
    *,
    deadline: float,
    operation_id: str,
) -> PageState:
    """返回调用方指定的职位或消息列表，并核验页面类别。"""

    if target not in (NavigationTarget.JOBS, NavigationTarget.MESSAGES,
                      NavigationTarget.JOBS.value, NavigationTarget.MESSAGES.value):
        raise ValueError("target must be jobs or messages")
    navigation_target = NavigationTarget(target)
    page, ui_xml = _read_page(actions, deadline=deadline, operation_id=operation_id)
    return _navigate_to_list(
        actions,
        page,
        ui_xml,
        navigation_target,
        deadline=deadline,
        operation_id=operation_id,
    )
