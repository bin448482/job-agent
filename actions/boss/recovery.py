"""采集配对 UI 证据、复核并关闭已知防骗弹窗、执行受限单步确认。"""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from typing import TYPE_CHECKING

from actions.device.interface import DeviceError, DeviceKey

from . import messages, navigation
from .types import (
    BossActionError,
    ClickableCandidate,
    DialogAcknowledgmentResult,
    PageKind,
    PageState,
    RecoveryEvidence,
)

if TYPE_CHECKING:
    from .actions import BossActions


# 程序绑定的关闭/知悉语义允许列表；未列出的“确定/确认删除”等一律不点击。
DISMISS_LABELS = ("知道了", "我知道了", "关闭", "关闭弹窗")
# 与 llm.schemas.UiCandidateId 对齐：外部只能传入受长度和字符集限制的候选 ID，
# 防止任意文本进入公开 trace 参数。
_CANDIDATE_ID = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


def is_valid_candidate_id(value: object) -> bool:
    """校验候选 ID 是否满足已合并 UiCandidateId 的长度和字符集合同。"""

    return isinstance(value, str) and _CANDIDATE_ID.fullmatch(value) is not None


def is_dismiss_label(value: object) -> bool:
    """只把程序已绑定为关闭/知悉的可见文案认作可执行恢复语义。"""

    return isinstance(value, str) and value.strip() in DISMISS_LABELS


def _candidate_label(node: ET.Element) -> str | None:
    """取候选子树内唯一的可见标签，多标签或空标签时不猜测。"""

    labels: list[str] = []
    for descendant in node.iter():
        if descendant.attrib.get("visible-to-user", "true").casefold() == "false":
            continue
        for name in ("text", "content-desc", "content_description"):
            value = descendant.attrib.get(name, "").strip()
            if value and value not in labels:
                labels.append(value)
    return labels[0] if len(labels) == 1 else None


def _candidate_identity(node: ET.Element) -> str:
    """返回节点可复现的 XML 身份，优先资源 ID，其次类名。"""

    resource = node.attrib.get("resource-id", "").strip()
    if resource:
        return f"resource:{resource}"
    class_name = node.attrib.get("class", "").strip()
    return f"class:{class_name}" if class_name else "node"


def _candidate_id(identity: str, bounds: tuple[int, int, int, int]) -> str:
    """按当前 XML 身份与边界生成不透明且可复现的候选 ID。"""

    payload = "|".join(
        (identity, str(bounds[0]), str(bounds[1]), str(bounds[2]), str(bounds[3]))
    )
    return "cand_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _candidate_bounds(node: ET.Element) -> tuple[int, int, int, int] | None:
    """返回可点击候选的有效边界；不可见、禁用或边界非法时返回 None。"""

    if node.attrib.get("clickable", "").casefold() != "true":
        return None
    if node.attrib.get("visible-to-user", "true").casefold() == "false":
        return None
    if node.attrib.get("enabled", "true").casefold() == "false":
        return None
    return messages._parse_bounds(node.attrib.get("bounds"))


def _candidates(roots: Iterable[ET.Element]) -> tuple[ClickableCandidate, ...]:
    """仅从指定 XML 子树提取去重候选，同身份同边界重叠标记为歧义。"""

    groups: dict[tuple[str, tuple[int, int, int, int]], list[ET.Element]] = {}
    for root in roots:
        for node in root.iter():
            bounds = _candidate_bounds(node)
            if bounds is None:
                continue
            groups.setdefault((_candidate_identity(node), bounds), []).append(node)

    candidates: list[ClickableCandidate] = []
    for (identity, bounds), nodes in groups.items():
        labels = tuple(_candidate_label(node) for node in nodes)
        ambiguous = len(nodes) > 1
        if ambiguous:
            label = labels[0] if len(set(labels)) == 1 else None
        else:
            label = labels[0]
        first = nodes[0]
        candidates.append(
            ClickableCandidate(
                candidate_id=_candidate_id(identity, bounds),
                label=label,
                bounds=bounds,
                resource_id=first.attrib.get("resource-id", "").strip() or None,
                class_name=first.attrib.get("class", "").strip() or None,
                ambiguous=ambiguous,
            )
        )
    return tuple(candidates)


def _dismiss_targets(roots: Iterable[ET.Element]) -> tuple[ET.Element, ...]:
    """按新鲜弹窗原始节点列出所有程序绑定为关闭/知悉的目标。"""

    targets: list[ET.Element] = []
    for root in roots:
        for node in root.iter():
            if _candidate_bounds(node) is None:
                continue
            if is_dismiss_label(_candidate_label(node)):
                targets.append(node)
    return tuple(targets)


def dialog_candidates(ui_xml: str) -> tuple[ClickableCandidate, ...]:
    """只返回最外层弹窗子树内的候选，供上层避免底层同名控件干扰。"""

    roots = navigation.dialog_roots(ET.fromstring(ui_xml))
    return _candidates(roots) if roots else ()


def _has_hierarchy_nodes(ui_xml: str) -> bool:
    """判断 UI XML 是否含根节点之外的可见层级内容。"""

    try:
        root = ET.fromstring(ui_xml)
    except ET.ParseError:
        return False
    return next(root.iter(), None) is not None and len(list(root)) > 0


def capture_evidence(
    actions: BossActions,
    *,
    deadline: float,
    operation_id: str,
) -> RecoveryEvidence:
    """读取当前 BOSS 页面、原始 XML 与截图，并仅从 XML 生成点击候选。

    聊天 Activity 上 ``uiautomator dump`` 失败或返回空层级时，仅降级为
    ``ui_xml=""`` 的截图证据并标记 ``visual_only``；其它页面或非 BOSS 前台
    保持原有错误合同。降级证据不能直接执行 XML 候选点击，只能由上层精确
    视觉合同复核后走固定安全关闭动作。
    """

    page: PageState
    ui_xml: str | None
    visual_only = False
    try:
        page, ui_xml = navigation._read_page(
            actions, deadline=deadline, operation_id=operation_id
        )
    except (BossActionError, DeviceError, ValueError) as error:
        try:
            foreground = actions.device.get_foreground_app(
                timeout_s=navigation._remaining_timeout(
                    actions, deadline, operation_id, None
                ),
                parent_operation_id=operation_id,
            )
        except DeviceError as foreground_error:
            if isinstance(error, DeviceError):
                raise error
            raise navigation._action_error(
                actions, foreground_error.reason, operation_id, None,
                device_error=foreground_error,
            ) from foreground_error
        if (
            foreground.package != actions.boss_package
            or not (foreground.activity or "").endswith("ChatRoomActivity")
        ):
            if isinstance(error, (BossActionError, DeviceError)):
                raise
            raise navigation._action_error(
                actions, "invalid_page", operation_id,
                PageState(PageKind.UNKNOWN, foreground.package, foreground.activity),
            ) from error
        page = PageState(
            PageKind.UNKNOWN, foreground.package, foreground.activity,
            ("visual_only", "chat_activity"),
        )
        ui_xml = ""
        visual_only = True
    if ui_xml is None:
        # 外部应用或无法读取层级时不截图，避免把其它应用画面当作 BOSS 证据。
        raise navigation._action_error(
            actions, "unsupported_page", operation_id, page
        )
    if (
        not visual_only
        and page.kind == PageKind.CHAT
        and "chat_activity" in page.markers
        and not _has_hierarchy_nodes(ui_xml)
    ):
        # 空 ``<hierarchy/>`` 无法证明聊天内容可见；按截图证据保守复核。
        page = PageState(
            PageKind.UNKNOWN, page.package, page.activity,
            ("visual_only", "chat_activity"),
        )
        ui_xml = ""
        visual_only = True
    try:
        screenshot = actions.device.screenshot(
            timeout_s=navigation._remaining_timeout(
                actions, deadline, operation_id, page
            ),
            parent_operation_id=operation_id,
        )
    except DeviceError as error:
        raise navigation._action_error(
            actions, error.reason, operation_id, page, device_error=error
        ) from error
    candidates = () if visual_only else _candidates((ET.fromstring(ui_xml),))
    return RecoveryEvidence(
        page=page,
        ui_xml=ui_xml,
        screenshot=screenshot,
        candidates=candidates,
    )


def acknowledge_dialog(
    actions: BossActions,
    candidate_id: str,
    *,
    deadline: float,
    operation_id: str,
    expected_label: str | None = None,
    expected_surface: str | None = None,
) -> DialogAcknowledgmentResult:
    """按新鲜弹窗内唯一关闭/知悉目标点击一次，并在点击前复核语义。

    ``expected_surface="anti_fraud_info"`` 时额外要求最新 XML 仍精确匹配
    “求职防骗提醒 / 谨防假offer”弹窗且目标边界等于该弹窗的唯一关闭控件，
    防止仅凭候选 ID 关闭其它弹窗或底层同名按钮。
    """

    if not is_valid_candidate_id(candidate_id):
        raise ValueError("candidate_id must match the UiCandidateId contract")

    page, ui_xml = navigation._read_page(
        actions, deadline=deadline, operation_id=operation_id
    )
    if page.kind != PageKind.DIALOG or ui_xml is None:
        raise navigation._action_error(
            actions, "not_dialog_page", operation_id, page
        )
    root = ET.fromstring(ui_xml)
    roots = navigation.dialog_roots(root)
    if not roots:
        raise navigation._action_error(
            actions, "not_dialog_page", operation_id, page
        )

    # 只在弹窗子树内重算候选，排除聊天消息卡片和底层同名的确认按钮。
    candidates = _candidates(roots)
    matches = [item for item in candidates if item.candidate_id == candidate_id]
    if not matches:
        raise navigation._action_error(
            actions, "candidate_stale", operation_id, page
        )
    if len(matches) > 1:
        raise navigation._action_error(
            actions, "candidate_ambiguous", operation_id, page
        )
    target = matches[0]
    if target.ambiguous:
        raise navigation._action_error(
            actions, "candidate_ambiguous", operation_id, page
        )
    if expected_surface == "anti_fraud_info":
        dialog = navigation.anti_fraud_info_dialog(root)
        if dialog.status != "ready" or dialog.dismiss_bounds is None:
            raise navigation._action_error(
                actions, "candidate_stale", operation_id, page
            )
        if target.bounds != dialog.dismiss_bounds:
            raise navigation._action_error(
                actions, "candidate_stale", operation_id, page
            )
        if expected_label is not None and dialog.dismiss_label != expected_label:
            raise navigation._action_error(
                actions, "candidate_semantics_changed", operation_id, page
            )
    else:
        if expected_label is not None and target.label != expected_label:
            # 同 ID/bounds 的控件含义已变化：计划绑定失效，不点击。
            raise navigation._action_error(
                actions, "candidate_semantics_changed", operation_id, page
            )
        if not is_dismiss_label(target.label):
            raise navigation._action_error(
                actions, "candidate_unsupported", operation_id, page
            )
        # 唯一性按新鲜弹窗原始节点判断：同组重叠的关闭目标也必须计入，
        # 不能先过滤 ambiguous 候选项，否则会漏掉其它可能被点击的目标。
        if len(_dismiss_targets(roots)) != 1:
            raise navigation._action_error(
                actions, "candidate_ambiguous", operation_id, page
            )

    messages._tap_node(actions, target.bounds, page, deadline, operation_id)
    try:
        new_page, _ = navigation._read_after_effect(
            actions,
            deadline=deadline,
            operation_id=operation_id,
            previous_page=page,
            wait_s=3.0,
        )
    except BossActionError as error:
        # 点击已经可能生效：页面无法重读时保留未知副作用，不重放点击。
        error.effect_may_have_occurred = True
        raise
    return DialogAcknowledgmentResult(candidate_id=candidate_id, page=new_page)


# 视觉合同确认精确防骗弹窗后使用的程序绑定候选 ID；只表达固定安全关闭动作。
ANTI_FRAUD_VISUAL_CANDIDATE_ID = "cand_anti_fraud_dismiss"


def dismiss_anti_fraud_visual(
    actions: BossActions,
    *,
    deadline: float,
    operation_id: str,
) -> DialogAcknowledgmentResult:
    """对视觉合同已确认的精确防骗信息弹窗执行固定安全 BACK 关闭并重读。

    仅在 BOSS ChatRoomActivity 前台执行一次系统返回键，不按坐标点击任何
    控件，避免误触确认/发送/删除类按钮；若重读因 XML 仍不可用而失败，返回
    标记 ``visual_only`` 的未确认页面交给上层重新视觉核对，不在此重复动作。
    """

    timeout_s = navigation._remaining_timeout(actions, deadline, operation_id, None)
    try:
        foreground = actions.device.get_foreground_app(
            timeout_s=timeout_s,
            parent_operation_id=operation_id,
        )
    except DeviceError as error:
        raise navigation._action_error(
            actions, error.reason, operation_id, None, device_error=error
        ) from error
    previous = PageState(
        PageKind.UNKNOWN, foreground.package, foreground.activity,
        ("visual_only", "chat_activity"),
    )
    if (
        foreground.package != actions.boss_package
        or not (foreground.activity or "").endswith("ChatRoomActivity")
    ):
        raise navigation._action_error(
            actions, "known_modal_page_mismatch", operation_id, previous
        )
    try:
        actions.device.press_key(
            DeviceKey.BACK,
            timeout_s=navigation._remaining_timeout(
                actions, deadline, operation_id, previous
            ),
            parent_operation_id=operation_id,
        )
    except DeviceError as error:
        raise navigation._action_error(
            actions, error.reason, operation_id, previous, device_error=error
        ) from error
    try:
        new_page, _ = navigation._read_after_effect(
            actions, deadline=deadline, operation_id=operation_id,
            previous_page=previous, wait_s=3.0,
        )
    except BossActionError as error:
        if error.reason in {"invalid_output", "command_failed"}:
            return DialogAcknowledgmentResult(
                candidate_id=ANTI_FRAUD_VISUAL_CANDIDATE_ID, page=previous,
            )
        error.effect_may_have_occurred = True
        raise
    return DialogAcknowledgmentResult(
        candidate_id=ANTI_FRAUD_VISUAL_CANDIDATE_ID, page=new_page,
    )
