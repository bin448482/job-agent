"""共享 BOSS 页面识别与导航 helper，按 B0 合同统一接收总预算和父操作 ID。"""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from actions.device.interface import DeviceError, DeviceKey

from ._xml import _parse_bounds
from .types import BossActionError, JobsSource, NavigationTarget, PageKind, PageState

if TYPE_CHECKING:
    from .actions import BossActions


BOSS_PACKAGE = "com.hpbr.bosszhipin"
_SALARY = re.compile(r"\d+(?:\.\d+)?\s*(?:-|~|至)\s*\d+(?:\.\d+)?\s*[kKwW万]")
_LOGIN_LABELS = {"登录", "登录/注册", "手机号登录", "验证码登录", "微信登录"}
# 聊天消息流内嵌卡片的容器资源后缀；卡片里的 dialog 按钮属于消息内容而非模态弹窗。
_INLINE_CARD_SUFFIXES = frozenset(
    {"ll_card_view", "ll_more_button_view", "ll_two_button_view"}
)
# 交换微信/电话确认框没有 dialog 资源，按唯一标题、交换号和唯一取消/确认识别。
_EXCHANGE_TITLES = frozenset({"确定与对方交换微信吗", "确定与对方交换电话吗"})
# 附件简历确认框：普通发送与海外 HR 跨境隐私同意两种标题。
_RESUME_CONFIRM_TITLES = frozenset({"确定发送附件简历吗", "确定与对方交换简历吗"})
# “与职位要求不匹配”建议弹层的唯一标题及说明稳定标记；只用于识别该建议层，不泛化任意弹窗。
_JOB_MATCH_SUGGESTION_TITLE = "与职位要求不匹配"
_JOB_MATCH_SUGGESTION_DESC_MARKERS = ("建议完善简历", "沟通其他职位")
# 已知求职防骗信息弹窗：只按精确标题、副标题和程序绑定的关闭控件识别，不泛化其它弹窗。
_ANTI_FRAUD_INFO_TITLE = "求职防骗提醒"
_ANTI_FRAUD_INFO_SUBTITLE = "谨防假offer"
_ANTI_FRAUD_KNOWN_CLOSE_LABELS = frozenset({"关闭", "关闭弹窗"})
_ANTI_FRAUD_CLOSE_RESOURCES = frozenset({"iv_close"})
_ANTI_FRAUD_IGNORED_CLOSE_LABEL = "关闭弹窗"
# 仅建议层容器是 overlay 独占结构；tv_desc/tv_reason/btn_go/iv_close 等通用字段
# 也可能出现在普通职位详情或聊天页（消息卡片/关闭控件），不能单独当作覆盖层。
_JOB_MATCH_SUGGESTION_OVERLAY_RESOURCES = frozenset({"cl_match_sheet"})

# 启动/进入应用瞬间页面可能尚未稳定；仅对 BOSS 包内 UNKNOWN 做有界小间隔重读。
_PAGE_POLL_INTERVAL_S = 0.1
# 可交给 open_messages 导航的已识别页面类别；LOGIN/DIALOG/UNKNOWN 不复用。
_OPEN_MESSAGES_REUSE_KINDS = frozenset({
    PageKind.HOME,
    PageKind.JOBS,
    PageKind.MESSAGES,
    PageKind.CHAT,
    PageKind.JOB_DETAIL,
})


def _resource_suffix(node: ET.Element) -> str:
    """返回节点资源 ID 的最后一段并规范化大小写，供结构判定复用。"""

    resource = node.attrib.get("resource-id", "").strip().casefold()
    return resource.rsplit("/", 1)[-1] if resource else ""


def _is_dialog_node(node: ET.Element) -> bool:
    """按资源 ID 或类名识别弹窗节点，与页面识别使用同一保守依据。"""

    return any(
        "dialog" in node.attrib.get(name, "").casefold()
        for name in ("resource-id", "class")
    )


def _inline_card_nodes(root: ET.Element) -> set[ET.Element]:
    """返回聊天消息流内嵌卡片子树内的所有节点，供排除其中的 dialog 按钮。"""

    inline: set[ET.Element] = set()
    for node in root.iter():
        if _resource_suffix(node) in _INLINE_CARD_SUFFIXES:
            inline.update(node.iter())
    return inline


def is_resume_confirmation(root: ET.Element) -> bool:
    """识别附件简历预览/跨境同意专有标题和独立按钮栏，排除聊天消息内容。"""
    titles = [node for node in root.iter() if _resource_suffix(node) == "mtitleview"
              and node.get("text", "").strip().rstrip("？?") in _RESUME_CONFIRM_TITLES]
    return len(titles) == 1 and any(_resource_suffix(node) == "ll_buttons" for node in root.iter())


def is_exchange_confirmation(root: ET.Element) -> bool:
    """识别交换微信/电话确认框：唯一交换标题、交换号文本和唯一取消/确认按钮。"""

    titles = [node for node in root.iter()
              if _resource_suffix(node) == "mtitleview"
              and node.get("text", "").strip().rstrip("？?") in _EXCHANGE_TITLES]
    if len(titles) != 1:
        return False
    if sum(1 for node in root.iter() if _resource_suffix(node) == "mexchangetext") != 1:
        return False
    labels = [node.get("text", "").strip() for node in root.iter()
              if node.attrib.get("clickable", "").casefold() == "true"]
    return labels.count("取消") == 1 and labels.count("确认") == 1


def is_continue_job_confirmation(root: ET.Element) -> bool:
    """识别聊天内“已沟通过/新职位继续沟通”专有确认框。

    该提示没有 dialog 资源，但与附件预览/交换确认一样使用 ``cl_container`` 容器；
    仅当标题、正文、按钮栏和唯一取消/沟通按钮同时成立时认定为真实弹窗。
    聊天消息流内的同名字段（``tv_content_text``）出现时保持不是弹窗。
    """

    if any(_resource_suffix(node) == "tv_content_text" for node in root.iter()):
        return False
    titles = [
        node for node in root.iter()
        if _resource_suffix(node) == "tv_title"
        and node.get("text", "").strip() == "温馨提示"
    ]
    contents = [
        node for node in root.iter()
        if _resource_suffix(node) == "tv_content"
        and "继续沟通" in node.get("text", "")
    ]
    if len(titles) != 1 or len(contents) != 1:
        return False
    if not any(_resource_suffix(node) == "ll_buttons" for node in root.iter()):
        return False
    labels = [
        node.get("text", "").strip() for node in root.iter()
        if node.attrib.get("clickable", "").casefold() == "true"
    ]
    return (
        labels.count("取消") == 1
        and labels.count("沟通新职位") + labels.count("继续沟通") == 1
    )


@dataclass(frozen=True)
class JobMatchSuggestionDialog:
    """描述“与职位要求不匹配”建议弹层的结构化识别结果。

    ``status`` 为 ``absent``（不是该弹层）、``ready``（结构证据完整且唯一
    可点击关闭目标）、``ambiguous``（标题成立但结构/关闭控件歧义或缺失）或
    ``unrecognized``（存在建议层结构字段但标题不符，按未识别覆盖层保守处理）。
    ``reason`` 仅保存稳定结构原因，不包含 UI 正文；``close_bounds`` 仅在
    ``ready`` 时给出唯一 ``iv_close`` 的有效边界。
    """

    status: str
    close_bounds: tuple[int, int, int, int] | None = None
    reason: str | None = None


def job_match_suggestion_dialog(root: ET.Element) -> JobMatchSuggestionDialog:
    """按唯一标题、说明、建议层结构字段与唯一可点击 ``iv_close`` 识别不匹配建议层。

    普通职位详情、普通聊天页、普通 dialog、登录页或其它弹窗缺少这些专有结构
    时返回 ``absent``；聊天页/详情中常见的 ``tv_desc``/``tv_reason``/``btn_go``/
    ``iv_close`` 等通用字段不构成建议层证据。标题存在但说明/关闭按钮缺失、
    重复或不可点击时返回 ``ambiguous``；标题不符但保留建议层独占容器
    ``cl_match_sheet`` 或带“建议完善简历/沟通其他职位”标记的 ``tv_desc`` 时
    返回 ``unrecognized``，由调用方保守停止且不猜点击目标。
    """

    nodes = tuple(root.iter())
    titles = [
        node for node in nodes
        if _resource_suffix(node) == "tv_title"
        and node.attrib.get("text", "").strip() == _JOB_MATCH_SUGGESTION_TITLE
    ]
    descs = [
        node for node in nodes
        if _resource_suffix(node) == "tv_desc"
        and node.attrib.get("text", "").strip()
    ]
    if not titles:
        has_overlay_container = any(
            _resource_suffix(node) in _JOB_MATCH_SUGGESTION_OVERLAY_RESOURCES
            for node in nodes
        )
        has_overlay_desc = any(
            any(marker in node.attrib.get("text", "") for marker in _JOB_MATCH_SUGGESTION_DESC_MARKERS)
            for node in descs
        )
        if has_overlay_container or has_overlay_desc:
            return JobMatchSuggestionDialog("unrecognized", reason="title_mismatch")
        return JobMatchSuggestionDialog("absent")
    # 仅当“与职位要求不匹配”标题节点不唯一时判歧义；详情背景可有其它无关标题节点。
    if len(titles) != 1:
        return JobMatchSuggestionDialog("ambiguous", reason="title_not_unique")
    if len(descs) != 1:
        return JobMatchSuggestionDialog(
            "ambiguous", reason="desc_missing" if not descs else "desc_not_unique",
        )
    description = descs[0].attrib.get("text", "")
    if not any(marker in description for marker in _JOB_MATCH_SUGGESTION_DESC_MARKERS):
        return JobMatchSuggestionDialog("ambiguous", reason="desc_unrecognized")
    closes = [node for node in nodes if _resource_suffix(node) == "iv_close"]
    if not closes:
        return JobMatchSuggestionDialog("ambiguous", reason="close_missing")
    if len(closes) != 1:
        return JobMatchSuggestionDialog("ambiguous", reason="close_not_unique")
    close = closes[0]
    if (
        close.attrib.get("visible-to-user", "true").casefold() == "false"
        or close.attrib.get("enabled", "true").casefold() == "false"
        or close.attrib.get("clickable", "").casefold() != "true"
    ):
        return JobMatchSuggestionDialog("ambiguous", reason="close_unavailable")
    bounds = _parse_bounds(close.attrib.get("bounds"))
    if bounds is None:
        return JobMatchSuggestionDialog("ambiguous", reason="close_bounds_invalid")
    return JobMatchSuggestionDialog("ready", close_bounds=bounds)


@dataclass(frozen=True)
class AntiFraudInfoDialog:
    """描述已知“求职防骗提醒 / 谨防假offer”信息弹窗的精确识别结果。

    ``status`` 为 ``absent``（没有该弹窗特征）、``ready``（标题、副标题、作用域和
    唯一程序绑定关闭控件全部成立）或 ``ambiguous``（标题/副标题存在但缺失、重复、
    作用域无界或控件语义/数量不符）。``dismiss_bounds`` 与 ``dismiss_label`` 仅在
    ``ready`` 时给出唯一关闭目标；任何未识别弹窗都必须保持保守停止。
    """

    status: str
    dismiss_bounds: tuple[int, int, int, int] | None = None
    dismiss_label: str | None = None
    reason: str | None = None


def _visible_text_values(node: ET.Element) -> tuple[str, ...]:
    """取节点自身可见文本属性，忽略隐藏节点与空值。"""

    if node.attrib.get("visible-to-user", "true").casefold() == "false":
        return ()
    values: list[str] = []
    for name in ("text", "content-desc", "content_description"):
        value = node.attrib.get(name, "").strip()
        if value:
            values.append(value)
    return tuple(values)


def _subtree_single_label(node: ET.Element) -> str | None:
    """取子树内唯一可见标签；多标签或空标签时返回 None 不猜测。"""

    labels: list[str] = []
    for descendant in node.iter():
        for value in _visible_text_values(descendant):
            if value not in labels:
                labels.append(value)
    return labels[0] if len(labels) == 1 else None


def _clickable_bounds(node: ET.Element) -> tuple[int, int, int, int] | None:
    """返回可见、启用、可点击且几何有效的节点边界，否则返回 None。"""

    if node.attrib.get("visible-to-user", "true").casefold() == "false":
        return None
    if node.attrib.get("enabled", "true").casefold() == "false":
        return None
    if node.attrib.get("clickable", "").casefold() != "true":
        return None
    bounds = _parse_bounds(node.attrib.get("bounds"))
    if bounds is None:
        return None
    left, top, right, bottom = bounds
    if right <= left or bottom <= top:
        return None
    return bounds


def _anti_fraud_analysis(
    root: ET.Element,
) -> tuple[AntiFraudInfoDialog, ET.Element | None]:
    """在可见层级中定位精确防骗弹窗文本、共同作用域与唯一关闭控件。"""

    nodes = tuple(root.iter())
    title_nodes = [
        node for node in nodes
        if any(
            value == _ANTI_FRAUD_INFO_TITLE
            for value in _visible_text_values(node)
        )
    ]
    subtitle_nodes = [
        node for node in nodes
        if any(
            value.casefold() == _ANTI_FRAUD_INFO_SUBTITLE.casefold()
            for value in _visible_text_values(node)
        )
    ]
    if not title_nodes and not subtitle_nodes:
        return AntiFraudInfoDialog("absent"), None
    if not title_nodes:
        return AntiFraudInfoDialog("ambiguous", reason="title_missing"), None
    if len(title_nodes) != 1:
        return AntiFraudInfoDialog("ambiguous", reason="title_not_unique"), None
    if not subtitle_nodes:
        return AntiFraudInfoDialog("ambiguous", reason="subtitle_missing"), None
    if len(subtitle_nodes) != 1:
        return AntiFraudInfoDialog("ambiguous", reason="subtitle_not_unique"), None

    parents = {child: parent for parent in nodes for child in parent}
    title_node, subtitle_node = title_nodes[0], subtitle_nodes[0]
    title_ancestors: list[ET.Element] = []
    current: ET.Element | None = title_node
    while current is not None:
        title_ancestors.append(current)
        current = parents.get(current)
    subtitle_ancestors = set()
    current = subtitle_node
    while current is not None:
        subtitle_ancestors.add(current)
        current = parents.get(current)
    scope = next((node for node in title_ancestors if node in subtitle_ancestors), None)
    if scope is None:
        return AntiFraudInfoDialog("ambiguous", reason="scope_missing"), None
    inline = _inline_card_nodes(root)
    if scope in inline:
        return AntiFraudInfoDialog("ambiguous", reason="inline_card_scope"), None

    clickable: list[tuple[ET.Element, tuple[int, int, int, int], str | None, str]] = []
    for node in scope.iter():
        bounds = _clickable_bounds(node)
        if bounds is None:
            continue
        clickable.append((
            node, bounds, _subtree_single_label(node), _resource_suffix(node),
        ))
    primaries = [item for item in clickable if item[2] == "知道了"]
    closes = [
        item for item in clickable
        if item[2] in _ANTI_FRAUD_KNOWN_CLOSE_LABELS
        or (
            item[3] in _ANTI_FRAUD_CLOSE_RESOURCES
            and (item[2] is None or item[2] in _ANTI_FRAUD_KNOWN_CLOSE_LABELS)
        )
    ]
    if len(primaries) > 1:
        return AntiFraudInfoDialog("ambiguous", reason="dismiss_not_unique"), None
    if primaries:
        if len(closes) > 1:
            return AntiFraudInfoDialog("ambiguous", reason="close_not_unique"), None
        chosen = primaries[0]
        dismiss_label = "知道了"
    elif len(closes) == 1:
        chosen = closes[0]
        dismiss_label = chosen[2] or _ANTI_FRAUD_IGNORED_CLOSE_LABEL
    elif closes:
        return AntiFraudInfoDialog("ambiguous", reason="close_not_unique"), None
    else:
        return AntiFraudInfoDialog("ambiguous", reason="dismiss_missing"), None

    allowed_nodes = {item[0] for item in primaries + closes if item[0] is not None}
    for item in clickable:
        node, _bounds, label, resource = item
        if node in allowed_nodes or not label:
            continue
        if resource in _ANTI_FRAUD_CLOSE_RESOURCES and label in _ANTI_FRAUD_KNOWN_CLOSE_LABELS:
            continue
        return AntiFraudInfoDialog("ambiguous", reason="unexpected_control"), None
    if scope is root:
        # 无独立容器时只接受仅含该弹窗内容的完整层级，避免把底层聊天控件纳入作用域。
        if {"tv_content_text", "edittext_with_scrollbar"} & {
            _resource_suffix(node) for node in scope.iter()
        } or any(
            "edittext" in node.attrib.get("class", "").casefold()
            for node in scope.iter()
        ):
            return AntiFraudInfoDialog("ambiguous", reason="scope_unbounded"), None
    return (
        AntiFraudInfoDialog(
            "ready",
            dismiss_bounds=chosen[1],
            dismiss_label=dismiss_label,
        ),
        scope,
    )


def anti_fraud_info_dialog(root: ET.Element) -> AntiFraudInfoDialog:
    """精确识别“求职防骗提醒 / 谨防假offer”信息弹窗与唯一关闭控件。

    仅在精确标题、副标题都存在且各自唯一、作用域内存在唯一可点击 ``知道了``
    或唯一已知关闭控件、且没有其它带标签可点击控件时返回 ``ready``。标题存在但
    副标题/按钮缺失、重复、作用域不明或出现确认/取消等其它控件均返回
    ``ambiguous``，由调用方保守停止且绝不自动点击。
    """

    return _anti_fraud_analysis(root)[0]


def dialog_roots(root: ET.Element) -> tuple[ET.Element, ...]:
    """返回最外层真实弹窗子树，排除聊天消息流内嵌卡片里的同名按钮。"""

    inline = _inline_card_nodes(root)
    parents = {child: parent for parent in root.iter() for child in parent}
    matches = [
        node
        for node in root.iter()
        if node not in inline and _is_dialog_node(node)
    ]
    for node in root.iter():
        if node in inline or _resource_suffix(node) != "cl_container":
            continue
        panel = parents.get(node)
        if panel is not None and panel not in inline and (
            is_resume_confirmation(panel) or is_exchange_confirmation(panel)
            or is_continue_job_confirmation(panel)
        ):
            matches.append(panel)
    anti_fraud = anti_fraud_info_dialog(root)
    if anti_fraud.status == "ready":
        _anti, scope = _anti_fraud_analysis(root)
        if scope is not None and scope not in inline:
            matches.append(scope)
    match_set = set(matches)
    roots: list[ET.Element] = []
    for node in matches:
        ancestor = parents.get(node)
        while ancestor is not None and ancestor not in match_set:
            ancestor = parents.get(ancestor)
        if ancestor is None:
            roots.append(node)
    return tuple(dict.fromkeys(roots))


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
    empty_hierarchy = len(list(root)) == 0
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
    suggestion = job_match_suggestion_dialog(root)
    suggestion_marker = {
        "ready": "job_match_suggestion",
        "ambiguous": "job_match_suggestion_ambiguous",
        "unrecognized": "job_match_suggestion_unrecognized",
    }.get(suggestion.status)

    def marked(state: PageState) -> PageState:
        """在已识别的职位详情或弹窗状态上附加建议层结构标记，供紧邻动作观察变化。"""

        if suggestion_marker and state.kind in {PageKind.JOB_DETAIL, PageKind.DIALOG}:
            return replace(state, markers=(*state.markers, suggestion_marker))
        return state

    # 会话列表行以 tv_name + tv_time_v2/tv_msg 识别；筛选面板未展开时看不到“未读/已读”。
    message_rows = "recyclerview" in resources and "tv_name" in resource_suffixes and (
        "tv_time_v2" in resource_suffixes or "tv_msg" in resource_suffixes
    )
    anti_fraud = anti_fraud_info_dialog(root)
    if anti_fraud.status == "ready":
        return PageState(
            PageKind.DIALOG, foreground_package, foreground_activity,
            ("anti_fraud_info_dialog",),
        )
    if anti_fraud.status == "ambiguous":
        return PageState(
            PageKind.DIALOG, foreground_package, foreground_activity,
            ("anti_fraud_info_ambiguous",),
        )
    if any(value.casefold() in _LOGIN_LABELS for value in text_values) or "login" in resources:
        return PageState(PageKind.LOGIN, foreground_package, foreground_activity, ("login_marker",))
    # 仅聊天消息内嵌卡片里的 dialog 按钮不算模态弹窗；真实弹窗仍优先识别。
    if dialog_roots(root):
        return marked(PageState(PageKind.DIALOG, foreground_package, foreground_activity, ("dialog_resource",)))
    if foreground_activity and foreground_activity.endswith("ChatRoomActivity"):
        markers = ("chat_activity",) + (("empty_hierarchy",) if empty_hierarchy else ())
        return PageState(PageKind.CHAT, foreground_package, foreground_activity, markers)
    if foreground_activity and foreground_activity.endswith("BossJobPagerActivity"):
        return marked(PageState(PageKind.JOB_DETAIL, foreground_package, foreground_activity, ("job_pager_activity",)))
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
        return marked(PageState(PageKind.JOB_DETAIL, foreground_package, foreground_activity, ("job_detail_marker",)))
    message_filters = all(label in text for label in ("全部", "未读", "已读"))
    if message_filters:
        return PageState(PageKind.MESSAGES, foreground_package, foreground_activity, ("message_filters",))
    if (foreground_activity and foreground_activity.endswith("GeekInteractAllActivity")
            and {"recycler_view", "tv_tab_name"}.issubset(resource_suffixes)):
        # “综合推荐”是页面标题，不能据此推断推荐来源；该版本标签不暴露选中状态。
        return PageState(PageKind.JOBS, foreground_package, foreground_activity,
                         ("interact_job_cards", "source_selection_unexposed"))
    if "推荐" in text and _SALARY.search(text):
        return PageState(
            PageKind.JOBS,
            foreground_package,
            foreground_activity,
            ("recommended_job_cards",),
            JobsSource.RECOMMENDED,
        )
    if {"rv_list", "tv_position_name", "tv_company_name", "tv_salary_statue"}.issubset(resource_suffixes):
        return PageState(PageKind.JOBS, foreground_package, foreground_activity, ("job_cards",))
    if "rv_list" in resource_suffixes and "新职位" in text_values and "推荐" not in text_values:
        return PageState(
            PageKind.JOBS, foreground_package, foreground_activity,
            ("new_jobs_list_label",), JobsSource.NEW_NOTICE,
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
        page = _classify_ui(
            foreground.package,
            foreground.activity,
            ui_xml,
            boss_package=actions.boss_package,
        )
        if page.kind == PageKind.JOBS and page.source is None:
            remembered_source = getattr(actions, "_jobs_source", None)
            if remembered_source is not None:
                page = replace(page, source=remembered_source)
        if page.kind == PageKind.CHAT and "empty_hierarchy" in page.markers:
            # 聊天页空层级不能证明任何聊天内容可读；交给受限 visual_only 恢复合同。
            raise _action_error(
                actions, "empty_ui", operation_id,
                PageState(
                    PageKind.UNKNOWN, page.package, page.activity,
                    ("empty_hierarchy", "chat_activity"),
                ),
            )
        return page, ui_xml
    except ValueError as error:
        if foreground.activity and foreground.activity.endswith("ChatRoomActivity"):
            raise _action_error(
                actions, "empty_ui", operation_id,
                PageState(
                    PageKind.UNKNOWN, foreground.package, foreground.activity,
                    ("empty_hierarchy", "chat_activity"),
                ),
            ) from error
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


def _wait_for_supported_page(
    actions: BossActions,
    *,
    deadline: float,
    operation_id: str,
    page: PageState,
    ui_xml: str | None,
) -> tuple[PageState, str | None]:
    """在共享剩余预算内重读 BOSS 包内暂态 UNKNOWN 页，直到识别或预算耗尽。

    每次轮询都重新读取前台与最新 XML，不复用旧 unknown 快照；LOGIN、DIALOG、
    非 BOSS 前台和已识别页面立即返回，保持原有失败/恢复合同。
    """

    while page.package == actions.boss_package and page.kind == PageKind.UNKNOWN:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(_PAGE_POLL_INTERVAL_S, remaining))
        if deadline - time.monotonic() <= 0:
            break
        page, ui_xml = _read_page(actions, deadline=deadline, operation_id=operation_id)
    return page, ui_xml


def _reusable_open_messages_before(
    actions: BossActions,
    before: tuple[PageState, str | None] | None,
    *,
    deadline: float,
    operation_id: str,
) -> tuple[PageState, str] | None:
    """仅复用已识别、XML 有效且前台包/Activity/分类仍一致的导航快照。"""

    if not (isinstance(before, tuple) and len(before) == 2):
        return None
    page, xml = before
    if (
        not isinstance(page, PageState)
        or page.kind not in _OPEN_MESSAGES_REUSE_KINDS
        or page.package != actions.boss_package
        or not isinstance(xml, str)
        or not xml.strip()
    ):
        return None
    try:
        foreground = actions.device.get_foreground_app(
            timeout_s=_remaining_timeout(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
    except DeviceError:
        return None
    if foreground.package != actions.boss_package or foreground.activity != page.activity:
        return None
    try:
        classified = _classify_ui(
            foreground.package, foreground.activity, xml,
            boss_package=actions.boss_package,
        )
    except ValueError:
        return None
    if classified.kind != page.kind:
        return None
    return page, xml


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


def _chat_back_point(ui_xml: str | None) -> tuple[int, int] | None:
    """从当前聊天 XML 定位唯一可见可点击的头返回，排除消息流和无效边界。"""

    from . import shortcuts

    try:
        root = ET.fromstring(ui_xml)
    except (ET.ParseError, TypeError):
        return None
    parents = {child: parent for parent in root.iter() for child in parent}
    candidates = []
    for node in root.iter():
        if (_resource_suffix(node) != "iv_back"
                or shortcuts._inside_message_flow(node, parents)
                or node.get("clickable", "").casefold() != "true"):
            continue
        current = node
        while current is not None and shortcuts._visible(current):
            current = parents.get(current)
        if current is not None:
            continue
        bounds = _parse_bounds(node.get("bounds"))
        if bounds is not None:
            candidates.append(bounds)
    if len(candidates) != 1:
        return None
    left, top, right, bottom = candidates[0]
    return (left + right) // 2, (top + bottom) // 2


def _navigate_tab(
    actions: BossActions,
    page: PageState,
    ui_xml: str,
    target: NavigationTarget,
    *,
    deadline: float,
    operation_id: str,
    earlier_effect: bool = False,
) -> tuple[PageState, str | None]:
    """按最新 UI 层级定位底部列表入口，点击后重新读取并验证页面及最终 XML。"""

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
            new_page, new_xml = _read_after_effect(
                actions,
                deadline=deadline,
                operation_id=operation_id,
                previous_page=current_page,
            )
    if new_page.kind != expected:
        raise _action_error(actions, "navigation_not_confirmed", operation_id, new_page,
                            effect_may_have_occurred=True)
    return new_page, new_xml


def _back_until_changed(
    actions: BossActions,
    page: PageState,
    *,
    deadline: float,
    operation_id: str,
    max_attempts: int,
    current_page: PageState | None = None,
    ui_xml: str | None = None,
) -> tuple[PageState, str | None, int]:
    """复用可选当前页有界尝试 BACK；每次只读按键后页面，返回已用次数。"""

    if max_attempts > 0 and current_page is None:
        current_page, ui_xml = _read_page(actions, deadline=deadline, operation_id=operation_id)
    if current_page is not None and current_page != page:
        return current_page, ui_xml, 0
    for attempt in range(max_attempts):
        try:
            actions.device.press_key(
                DeviceKey.BACK,
                timeout_s=_remaining_timeout(actions, deadline, operation_id, current_page),
                parent_operation_id=operation_id,
            )
        except BossActionError as error:
            error.effect_may_have_occurred |= attempt > 0
            raise
        except DeviceError as error:
            raise _action_error(actions, error.reason, operation_id, current_page,
                                effect_may_have_occurred=attempt > 0, device_error=error) from error
        new_page, ui_xml = _read_after_effect(
            actions, deadline=deadline, operation_id=operation_id,
            previous_page=current_page, wait_s=2.0,
        )
        if new_page != current_page:
            return new_page, ui_xml, attempt + 1
        current_page = new_page
    raise _action_error(actions, "navigation_not_confirmed", operation_id, page,
                        effect_may_have_occurred=True)


def _navigate_to_list_snapshot(
    actions: BossActions,
    page: PageState,
    ui_xml: str | None,
    target: NavigationTarget,
    *,
    deadline: float,
    operation_id: str,
    earlier_effect: bool = False,
    reuse_current_page: bool = False,
) -> tuple[PageState, str | None]:
    """逐页核验返回目标，返回最终页面与最后读取的 XML；错误落地不再回退。"""

    expected = PageKind.JOBS if target == NavigationTarget.JOBS else PageKind.MESSAGES
    if page.kind == expected:
        return page, ui_xml
    back_attempts = 0
    while page.kind in (PageKind.CHAT, PageKind.JOB_DETAIL) or (
        target == NavigationTarget.MESSAGES and page.kind == PageKind.JOBS
        and page.activity and page.activity.endswith("GeekInteractAllActivity")
    ):
        if back_attempts >= 4:
            raise _action_error(actions, "navigation_not_confirmed", operation_id, page,
                                effect_may_have_occurred=True)
        prior = page
        try:
            page, ui_xml, used = _back_until_changed(
                actions, page, deadline=deadline, operation_id=operation_id,
                max_attempts=4-back_attempts,
                current_page=page if reuse_current_page else None, ui_xml=ui_xml,
            )
        except (BossActionError, DeviceError) as error:
            error.effect_may_have_occurred |= earlier_effect
            raise
        back_attempts += used
        earlier_effect = True
        if page.kind == expected:
            return page, ui_xml
        if (page.package != actions.boss_package or page.kind == prior.kind
                or target == NavigationTarget.JOBS and page.kind == PageKind.MESSAGES):
            raise _action_error(actions, "navigation_wrong_page", operation_id, page,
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


def _navigate_to_list(
    actions: BossActions,
    page: PageState,
    ui_xml: str | None,
    target: NavigationTarget,
    *,
    deadline: float,
    operation_id: str,
    earlier_effect: bool = False,
    reuse_current_page: bool = False,
) -> PageState:
    """逐页核验返回目标，返回页面类别；内部保留最终 XML 供紧邻列表读取复用。"""

    return _navigate_to_list_snapshot(
        actions, page, ui_xml, target,
        deadline=deadline, operation_id=operation_id,
        earlier_effect=earlier_effect, reuse_current_page=reuse_current_page,
    )[0]


def _enter_app_snapshot(
    actions: BossActions, *, deadline: float, operation_id: str,
) -> tuple[PageState, str | None]:
    """必要时启动 BOSS，并在共享预算内等待暂态 unknown 页变成已识别页面。"""

    page, ui_xml = _read_page(actions, deadline=deadline, operation_id=operation_id)
    if page.package == actions.boss_package:
        try:
            return _wait_for_supported_page(
                actions, deadline=deadline, operation_id=operation_id,
                page=page, ui_xml=ui_xml,
            )
        except BossActionError as error:
            error.page = error.page or page
            raise
        except DeviceError as error:
            raise _action_error(actions, error.reason, operation_id, page,
                                device_error=error) from error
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
    new_page, new_xml = _read_after_effect(
        actions,
        deadline=deadline,
        operation_id=operation_id,
        previous_page=page,
    )
    if new_page.package != actions.boss_package:
        raise _action_error(actions, "launch_not_confirmed", operation_id, new_page,
                            effect_may_have_occurred=True)
    try:
        return _wait_for_supported_page(
            actions, deadline=deadline, operation_id=operation_id,
            page=new_page, ui_xml=new_xml,
        )
    except BossActionError as error:
        error.page = error.page or new_page
        error.effect_may_have_occurred = True
        raise
    except DeviceError as error:
        raise _action_error(actions, error.reason, operation_id, new_page,
                            effect_may_have_occurred=True, device_error=error) from error


def enter_app(actions: BossActions, *, deadline: float, operation_id: str) -> PageState:
    """必要时启动 BOSS，并在超时内重读暂态 unknown 后返回实际页面。"""

    return _enter_app_snapshot(actions, deadline=deadline, operation_id=operation_id)[0]


def open_messages(
    actions: BossActions, *, deadline: float, operation_id: str,
    before: tuple[PageState, str | None] | None = None,
) -> PageState:
    """仅复用有效快照；unknown/失效快照或启动后暂态页在预算内重读后再导航。"""

    snapshot = _reusable_open_messages_before(
        actions, before, deadline=deadline, operation_id=operation_id,
    )
    if snapshot is not None:
        page, ui_xml = snapshot
    else:
        page, ui_xml = _read_page(actions, deadline=deadline, operation_id=operation_id)
    if page.package != actions.boss_package:
        page, ui_xml = _enter_app_snapshot(
            actions, deadline=deadline, operation_id=operation_id,
        )
        if page.package != actions.boss_package:
            raise _action_error(
                actions, "launch_not_confirmed", operation_id, page,
                effect_may_have_occurred=True,
            )
    else:
        try:
            page, ui_xml = _wait_for_supported_page(
                actions, deadline=deadline, operation_id=operation_id,
                page=page, ui_xml=ui_xml,
            )
        except BossActionError as error:
            error.page = error.page or page
            raise
        except DeviceError as error:
            raise _action_error(actions, error.reason, operation_id, page,
                                device_error=error) from error
        if page.package != actions.boss_package:
            raise _action_error(actions, "navigation_wrong_page", operation_id, page)
    if ui_xml is None:
        raise _action_error(
            actions, "invalid_page", operation_id, page,
            effect_may_have_occurred=page.package == actions.boss_package,
        )
    if page.kind in {PageKind.LOGIN, PageKind.DIALOG, PageKind.UNKNOWN}:
        raise _action_error(
            actions, "unsupported_page", operation_id, page,
            effect_may_have_occurred=page.package == actions.boss_package,
        )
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
    """从新职位通知进入并核验真实来源；推荐列表不作为新职位替代入口。"""

    page, ui_xml = _read_page(actions, deadline=deadline, operation_id=operation_id)
    earlier_effect = False
    if page.package != actions.boss_package:
        enter_app(actions, deadline=deadline, operation_id=operation_id)
        earlier_effect = True
        try:
            page, ui_xml = _read_page(actions, deadline=deadline, operation_id=operation_id)
        except BossActionError as error:
            error.effect_may_have_occurred = True
            raise
    if source == JobsSource.RECOMMENDED:
        page = _navigate_to_list(
            actions, page, ui_xml, NavigationTarget.JOBS,
            deadline=deadline, operation_id=operation_id,
        )
        if page.source != JobsSource.RECOMMENDED:
            raise _action_error(actions, "source_unverified", operation_id, page)
        return page
    if source != JobsSource.NEW_NOTICE:
        raise _action_error(actions, "source_unverified", operation_id, page)
    if page.kind == PageKind.JOBS:
        if page.source == JobsSource.NEW_NOTICE:
            return page
        if page.source is None and getattr(actions, "_jobs_source", None) == JobsSource.NEW_NOTICE:
            return replace(page, source=JobsSource.NEW_NOTICE)
    if page.kind != PageKind.MESSAGES:
        page = _navigate_to_list(
            actions, page, ui_xml, NavigationTarget.MESSAGES,
            deadline=deadline, operation_id=operation_id,
            earlier_effect=earlier_effect,
        )
        try:
            page, ui_xml = _read_page(actions, deadline=deadline, operation_id=operation_id)
        except BossActionError as error:
            error.effect_may_have_occurred = True
            raise
    if page.kind != PageKind.MESSAGES or ui_xml is None:
        raise _action_error(actions, "notification_list_unavailable", operation_id, page)

    from . import messages

    direction = "up"
    reversed_direction = False
    seen: set[tuple[tuple[str | None, tuple[str, ...]], ...]] = set()
    while True:
        listing = messages._list_page(page, ui_xml)
        matches = [
            item for item in listing.items
            if item.kind == messages.ConversationKind.SYSTEM
            and any("发布了新职位" in label for label in item.raw_labels)
        ]
        if matches:
            if len(matches) > 1:
                raise _action_error(actions, "notification_ambiguous", operation_id, page)
            return _open_notification_with_retry(
                actions, page, ui_xml, deadline=deadline, operation_id=operation_id,
            )

        signature = tuple((messages.conversation_identity(item.ref), item.raw_labels) for item in listing.items)
        if signature in seen:
            changed = False
        else:
            seen.add(signature)
            messages._swipe(
                actions, page, direction=direction,
                deadline=deadline, operation_id=operation_id,
            )
            new_page, new_xml = _read_page(actions, deadline=deadline, operation_id=operation_id)
            if new_page.kind != PageKind.MESSAGES or new_xml is None:
                raise _action_error(
                    actions, "notification_search_unconfirmed", operation_id, new_page,
                    effect_may_have_occurred=True,
                )
            new_listing = messages._list_page(new_page, new_xml)
            new_signature = tuple((messages.conversation_identity(item.ref), item.raw_labels) for item in new_listing.items)
            changed = new_signature != signature
            page, ui_xml = new_page, new_xml
        if changed:
            continue
        if not reversed_direction:
            reversed_direction = True
            direction = "down"
            seen.clear()
            continue
        # This is a recognized, exhausted notification search rather than a
        # navigation failure. Keep the current messages page visible and let
        # callers distinguish it from an opened new-jobs list.
        return replace(page, markers=(*page.markers, "no_notification"))


def _open_notification_with_retry(
    actions: BossActions, page: PageState, ui_xml: str, *, deadline: float, operation_id: str,
) -> PageState:
    """仅在最新消息页仍有唯一通知时重定位重试，最多三次且离页后不再点击。"""
    from . import messages

    for attempt in range(3):
        matches = [item for item in messages._list_page(page, ui_xml).items
                   if item.kind == messages.ConversationKind.SYSTEM
                   and any("发布了新职位" in label for label in item.raw_labels)]
        if len(matches) > 1:
            raise _action_error(actions, "notification_ambiguous", operation_id, page,
                                effect_may_have_occurred=attempt > 0)
        points = _notification_title_points(ui_xml)
        if len(matches) != 1 or len(points) != 1:
            raise _action_error(actions, "notification_target_unavailable", operation_id, page,
                                effect_may_have_occurred=attempt > 0)
        _tap_notification_point(actions, points[0], page, deadline, operation_id)
        try:
            page, ui_xml = _read_page(actions, deadline=deadline, operation_id=operation_id)
            if page.kind == PageKind.MESSAGES:
                time.sleep(min(2, _remaining_timeout(actions, deadline, operation_id, page)))
                page, ui_xml = _read_page(actions, deadline=deadline, operation_id=operation_id)
        except (BossActionError, DeviceError) as error:
            error.effect_may_have_occurred = True
            raise
        if page.kind != PageKind.MESSAGES:
            return _wait_notification_jobs(
                actions, deadline=deadline, operation_id=operation_id, previous_page=page,
            )
        if ui_xml is None or page.package != actions.boss_package:
            break
    raise _action_error(actions, "notification_stale", operation_id, page,
                        effect_may_have_occurred=True)


def _wait_notification_jobs(
    actions: BossActions, *, deadline: float, operation_id: str, previous_page: PageState,
) -> PageState:
    """通知点击后有限轮询新职位标签及卡片，容忍前台Activity与UI切换不同步。"""

    from . import jobs

    load_deadline = min(deadline, time.monotonic() + 12)
    page = previous_page
    tab_clicked = False
    tab_unavailable = False
    for read_count in range(5):
        try:
            page, xml = _read_page(actions, deadline=load_deadline, operation_id=operation_id)
            if xml is not None and page.package == actions.boss_package:
                root = ET.fromstring(xml)
                tabs = [node for node in root.iter()
                        if node.get("resource-id", "").endswith("tv_tab_name")]
                if tabs and not tab_clicked:
                    try:
                        _select_notification_jobs_tab(
                            actions, page, xml, deadline=load_deadline, operation_id=operation_id,
                        )
                        tab_clicked = True
                    except BossActionError as error:
                        if error.reason != "new_job_tab_unavailable":
                            raise
                        tab_unavailable = True
                # Preserve the established explicit standalone new-list label
                # contract; a recommendation label alone never proves source.
                labels = {node.get("text", "").strip() for node in root.iter()}
                explicit_new_list = not tabs and "新职位" in labels and not any(
                    "推荐" in label for label in labels
                )
                if tab_clicked and tabs or explicit_new_list:
                    try:
                        snapshot = jobs._list_snapshot(
                            actions, deadline=load_deadline, operation_id=operation_id,
                        )
                    except BossActionError as error:
                        if error.reason not in {"unsupported_page", "invalid_bounds"}:
                            raise
                    else:
                        if snapshot.cards and snapshot.page.status == "ready":
                            actions._jobs_source = JobsSource.NEW_NOTICE
                            return replace(snapshot.state, source=JobsSource.NEW_NOTICE)
        except (BossActionError, DeviceError) as error:
            error.effect_may_have_occurred = True
            raise
        remaining = load_deadline - time.monotonic()
        if read_count == 4 or remaining <= 0:
            break
        time.sleep(min(3, remaining))
    reason = "job_list_not_loaded"
    if page.kind == PageKind.MESSAGES:
        reason = "notification_stale"
    elif not tab_clicked:
        if tab_unavailable:
            reason = "new_job_tab_unavailable"
        elif page.source == JobsSource.RECOMMENDED:
            reason = "source_mismatch"
    raise _action_error(actions, reason, operation_id, page, effect_may_have_occurred=True)


def _select_notification_jobs_tab(
    actions: BossActions, page: PageState, ui_xml: str, *, deadline: float, operation_id: str,
) -> None:
    """仅在通知已打开的综合列表中选择唯一新职位标签，不猜测未暴露的selected。"""

    root = ET.fromstring(ui_xml)
    parents = {child: node for node in root.iter() for child in node}
    labels = [node for node in root.iter() if node.get("text", "").strip() == "新职位"
              and node.get("resource-id", "").endswith("tv_tab_name")]
    if len(labels) != 1:
        raise _action_error(actions, "new_job_tab_unavailable", operation_id, page,
                            effect_may_have_occurred=True)
    target = labels[0]
    while target.get("clickable") != "true" and target in parents:
        target = parents[target]
    bounds = _parse_bounds(target.get("bounds"))
    if target.get("clickable") != "true" or target.get("enabled") == "false" or bounds is None:
        raise _action_error(actions, "new_job_tab_unavailable", operation_id, page,
                            effect_may_have_occurred=True)
    left, top, right, bottom = bounds
    _tap_notification_point(actions, ((left + right) // 2, (top + bottom) // 2),
                            page, deadline, operation_id)


def _notification_title_points(ui_xml: str) -> tuple[tuple[int, int], ...]:
    """定位消息列表内通知标题文本，避开头像等行内死区。"""

    try:
        root = ET.fromstring(ui_xml)
    except ET.ParseError:
        return ()
    points: set[tuple[int, int]] = set()
    for node in root.iter():
        if not any("发布了新职位" in label for label in (
            node.attrib.get("text", "").strip(),
            node.attrib.get("content-desc", "").strip(),
        )):
            continue
        bounds = _parse_bounds(node.attrib.get("bounds"))
        if bounds is not None:
            left, top, right, bottom = bounds
            points.add(((left + right) // 2, (top + bottom) // 2))
    return tuple(sorted(points))


def _tap_notification_point(
    actions: BossActions,
    point: tuple[int, int],
    page: PageState,
    deadline: float,
    operation_id: str,
) -> None:
    """点击通知标题并验证目标坐标仍处于当前屏幕内。"""

    try:
        size = actions.device.get_screen_size(
            timeout_s=_remaining_timeout(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
        if not (0 <= point[0] < size.width and 0 <= point[1] < size.height):
            raise _action_error(actions, "target_out_of_bounds", operation_id, page)
        actions.device.tap(
            point[0], point[1],
            timeout_s=_remaining_timeout(actions, deadline, operation_id, page),
            parent_operation_id=operation_id,
        )
    except DeviceError as error:
        raise _action_error(actions, error.reason, operation_id, page, device_error=error) from error


def _reusable_return_before(
    actions: BossActions,
    before: tuple[PageState, str | None] | None,
    *,
    deadline: float,
    operation_id: str,
) -> tuple[PageState, str] | None:
    """核对前台包与 Activity 后复用调用方刚读到的页面与 XML；不符返回 None。"""

    if not (isinstance(before, tuple) and len(before) == 2):
        return None
    page, xml = before
    if (
        not isinstance(page, PageState)
        or page.kind not in {PageKind.CHAT, PageKind.MESSAGES}
        or page.package != actions.boss_package
        or not isinstance(xml, str)
        or not xml.strip()
    ):
        return None
    try:
        foreground = actions.device.get_foreground_app(
            timeout_s=_remaining_timeout(actions, deadline, operation_id, page),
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
        classified = _classify_ui(
            foreground.package, foreground.activity, xml,
            boss_package=actions.boss_package,
        )
    except ValueError:
        return None
    if classified.kind != page.kind:
        return None
    return page, xml


def return_to_snapshot(
    actions: BossActions,
    target: NavigationTarget | str,
    *,
    deadline: float,
    operation_id: str,
    before: tuple[PageState, str | None] | None = None,
) -> tuple[PageState, str | None]:
    """返回指定列表，并返回最终页面与最后读取的 XML。

    ``before`` 可选传入紧邻动作刚读到的同一 BOSS 页面与 XML：核对前台包、
    Activity 与最新页面分类后复用初读，跳过重复整页读取；任一不符即回退完整
    读取。聊天到消息优先一次头返回，未离开时复用读页回退 BACK。
    """

    if target not in (NavigationTarget.JOBS, NavigationTarget.MESSAGES,
                      NavigationTarget.JOBS.value, NavigationTarget.MESSAGES.value):
        raise ValueError("target must be jobs or messages")
    navigation_target = NavigationTarget(target)
    reused = _reusable_return_before(
        actions, before, deadline=deadline, operation_id=operation_id,
    )
    if reused is not None:
        page, ui_xml = reused
    else:
        page, ui_xml = _read_page(actions, deadline=deadline, operation_id=operation_id)
    earlier_effect = False
    try:
        if navigation_target == NavigationTarget.MESSAGES and page.kind == PageKind.CHAT:
            point = _chat_back_point(ui_xml)
            if point is not None:
                size = actions._cached_screen_size(
                    timeout_s=_remaining_timeout(actions, deadline, operation_id, page),
                    parent_operation_id=operation_id,
                )
                if 0 <= point[0] < size.width and 0 <= point[1] < size.height:
                    actions.device.tap(
                        *point, timeout_s=_remaining_timeout(actions, deadline, operation_id, page),
                        parent_operation_id=operation_id,
                    )
                    earlier_effect = True
                    page, ui_xml = _read_after_effect(
                        actions, deadline=deadline, operation_id=operation_id,
                        previous_page=page, wait_s=2.0,
                    )
                    if page.kind == PageKind.MESSAGES:
                        return page, ui_xml
                    if page.package != actions.boss_package:
                        raise _action_error(actions, "navigation_wrong_page", operation_id, page,
                                            effect_may_have_occurred=True)
        return _navigate_to_list_snapshot(
            actions,
            page,
            ui_xml,
            navigation_target,
            deadline=deadline,
            operation_id=operation_id,
            earlier_effect=earlier_effect,
            reuse_current_page=True,
        )
    except BossActionError as error:
        error.effect_may_have_occurred |= earlier_effect
        raise
    except DeviceError as error:
        raise _action_error(actions, error.reason, operation_id, page,
                            effect_may_have_occurred=earlier_effect, device_error=error) from error


def return_to(
    actions: BossActions,
    target: NavigationTarget | str,
    *,
    deadline: float,
    operation_id: str,
    before: tuple[PageState, str | None] | None = None,
) -> PageState:
    """返回指定列表；可选复用紧邻动作刚读到的页面与 XML，失效时回退完整读取。"""

    return return_to_snapshot(
        actions, target, deadline=deadline, operation_id=operation_id, before=before,
    )[0]
