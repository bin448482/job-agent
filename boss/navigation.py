"""共享 BOSS 页面识别与导航 helper，按 B0 合同统一接收总预算和父操作 ID。"""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from typing import TYPE_CHECKING

from .types import BossActionError, JobsSource, NavigationTarget, PageKind, PageState

if TYPE_CHECKING:
    from .actions import BossActions


BOSS_PACKAGE = "com.hpbr.bosszhipin"
_SALARY = re.compile(r"\d+(?:\.\d+)?\s*(?:-|~|至)\s*\d+(?:\.\d+)?\s*[kKwW万]")
_LOGIN_MARKERS = ("登录", "手机号登录", "验证码登录", "log in", "sign in")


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
) -> PageState:
    """根据合成可见 UI 标记保守识别页面，不保留页面正文或职位文本。"""

    if foreground_package != BOSS_PACKAGE:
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
    edit_field = False
    for node in root.iter():
        for name in ("text", "content-desc"):
            value = node.attrib.get(name, "").strip()
            if value:
                text_values.append(value)
        resource = node.attrib.get("resource-id", "").casefold()
        if resource:
            resource_values.append(resource)
        class_name = node.attrib.get("class", "").casefold()
        if "edittext" in class_name or "edit_text" in resource:
            edit_field = True

    text = " ".join(text_values).casefold()
    resources = " ".join(resource_values)
    if any(marker.casefold() in text for marker in _LOGIN_MARKERS) or "login" in resources:
        return PageState(PageKind.LOGIN, foreground_package, foreground_activity, ("login_marker",))
    if "dialog" in resources:
        return PageState(PageKind.DIALOG, foreground_package, foreground_activity, ("dialog_resource",))
    if edit_field and ("发送" in text or "send" in text) and (
        "聊天" in text or "chat" in resources or "message" in resources
    ):
        return PageState(PageKind.CHAT, foreground_package, foreground_activity, ("chat_controls",))
    if any(label in text for label in ("职位描述", "任职要求", "岗位职责")) or (
        "立即沟通" in text or "继续沟通" in text
    ):
        return PageState(PageKind.JOB_DETAIL, foreground_package, foreground_activity, ("job_detail_marker",))
    message_filters = all(label in text for label in ("全部", "未读", "已读"))
    if message_filters:
        return PageState(PageKind.MESSAGES, foreground_package, foreground_activity, ("message_filters",))
    if "推荐" in text and _SALARY.search(text):
        return PageState(PageKind.JOBS, foreground_package, foreground_activity, ("recommended_job_cards",))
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

    timeout_s = _remaining_timeout(actions, deadline, operation_id, None)
    foreground = actions.device.get_foreground_app(
        timeout_s=timeout_s,
        parent_operation_id=operation_id,
    )
    if foreground.package != BOSS_PACKAGE:
        return PageState(
            kind=PageKind.UNKNOWN,
            package=foreground.package,
            activity=foreground.activity,
            markers=("outside_boss",),
        )
    timeout_s = _remaining_timeout(actions, deadline, operation_id, None)
    ui_xml = actions.device.dump_ui(timeout_s=timeout_s, parent_operation_id=operation_id)
    try:
        return _classify_ui(foreground.package, foreground.activity, ui_xml)
    except ValueError as error:
        raise BossActionError(
            reason="invalid_page",
            page=PageState(PageKind.UNKNOWN, foreground.package, foreground.activity),
            trace_id=actions.device.trace.trace_id,
            operation_id=operation_id,
        ) from error


def _not_implemented(
    actions: BossActions,
    operation_id: str,
) -> BossActionError:
    """显式标记尚未实现的基线动作，避免成功返回伪装支持。"""

    return BossActionError(
        reason="not_implemented",
        page=None,
        trace_id=actions.device.trace.trace_id,
        operation_id=operation_id,
    )


def enter_app(actions: BossActions, *, deadline: float, operation_id: str) -> PageState:
    """声明进入 BOSS helper 的稳定签名；基线阶段明确报告未实现。"""

    raise _not_implemented(actions, operation_id)


def open_messages(actions: BossActions, *, deadline: float, operation_id: str) -> PageState:
    """声明消息列表 helper 的稳定签名；基线阶段明确报告未实现。"""

    raise _not_implemented(actions, operation_id)


def open_jobs(
    actions: BossActions,
    source: JobsSource | str,
    *,
    deadline: float,
    operation_id: str,
) -> PageState:
    """声明指定职位来源 helper 的稳定签名；基线阶段明确报告未实现。"""

    raise _not_implemented(actions, operation_id)


def return_to(
    actions: BossActions,
    target: NavigationTarget | str,
    *,
    deadline: float,
    operation_id: str,
) -> PageState:
    """声明返回职位或消息列表 helper 的稳定签名；基线阶段明确报告未实现。"""

    raise _not_implemented(actions, operation_id)
