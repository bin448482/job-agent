"""为未读工作流恢复设计采集配对 UI 证据并执行单步弹窗确认。"""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from typing import TYPE_CHECKING

from device.interface import DeviceError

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


# 仅接受明确表示“已读确认”的两个可见按钮文案，其它文本一律不支持。
_ACKNOWLEDGMENT_LABELS = ("知道了", "我知道了")
# 与 llm.schemas.UiCandidateId 对齐：外部只能传入受长度和字符集限制的候选 ID，
# 防止任意文本进入公开 trace 参数。
_CANDIDATE_ID = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


def is_valid_candidate_id(value: object) -> bool:
    """校验候选 ID 是否满足已合并 UiCandidateId 的长度和字符集合同。"""

    return isinstance(value, str) and _CANDIDATE_ID.fullmatch(value) is not None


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


def _is_dialog_node(node: ET.Element) -> bool:
    """按资源 ID 或类名识别弹窗容器，与页面识别使用同一保守依据。"""

    return any(
        "dialog" in node.attrib.get(name, "").casefold()
        for name in ("resource-id", "class")
    )


def _dialog_roots(root: ET.Element) -> tuple[ET.Element, ...]:
    """返回最外层弹窗子树，供确认按钮限定在弹窗内部。"""

    parents = {child: parent for parent in root.iter() for child in parent}
    matches = [node for node in root.iter() if _is_dialog_node(node)]
    match_set = set(matches)
    roots: list[ET.Element] = []
    for node in matches:
        ancestor = parents.get(node)
        while ancestor is not None and ancestor not in match_set:
            ancestor = parents.get(ancestor)
        if ancestor is None:
            roots.append(node)
    return tuple(dict.fromkeys(roots))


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


def _acknowledgment_targets(roots: Iterable[ET.Element]) -> tuple[ET.Element, ...]:
    """按新鲜弹窗原始节点列出所有可能的确认目标，不先合并歧义组。"""

    targets: list[ET.Element] = []
    for root in roots:
        for node in root.iter():
            if _candidate_bounds(node) is None:
                continue
            if _candidate_label(node) in _ACKNOWLEDGMENT_LABELS:
                targets.append(node)
    return tuple(targets)


def capture_evidence(
    actions: BossActions,
    *,
    deadline: float,
    operation_id: str,
) -> RecoveryEvidence:
    """读取当前 BOSS 页面、原始 XML 与截图，并仅从 XML 生成点击候选。"""

    page, ui_xml = navigation._read_page(
        actions, deadline=deadline, operation_id=operation_id
    )
    if ui_xml is None:
        # 外部应用或无法读取层级时不截图，避免把其它应用画面当作 BOSS 证据。
        raise navigation._action_error(
            actions, "unsupported_page", operation_id, page
        )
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
    return RecoveryEvidence(
        page=page,
        ui_xml=ui_xml,
        screenshot=screenshot,
        candidates=_candidates((ET.fromstring(ui_xml),)),
    )


def acknowledge_dialog(
    actions: BossActions,
    candidate_id: str,
    *,
    deadline: float,
    operation_id: str,
    allow_unique_dialog_control: bool = False,
) -> DialogAcknowledgmentResult:
    """按弹窗内唯一候选点击一次并重读页面；未知标签仅在唯一控件模式下允许。"""

    if not is_valid_candidate_id(candidate_id):
        raise ValueError("candidate_id must match the UiCandidateId contract")

    page, ui_xml = navigation._read_page(
        actions, deadline=deadline, operation_id=operation_id
    )
    if page.kind != PageKind.DIALOG or ui_xml is None:
        raise navigation._action_error(
            actions, "not_dialog_page", operation_id, page
        )
    dialog_roots = _dialog_roots(ET.fromstring(ui_xml))
    if not dialog_roots:
        raise navigation._action_error(
            actions, "not_dialog_page", operation_id, page
        )

    # 只在弹窗子树内重算候选，排除聊天 Activity 底层同名的确认按钮。
    candidates = _candidates(dialog_roots)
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
    if allow_unique_dialog_control:
        # 模型只能把未知标签候选当作恢复动作，前提是弹窗内只有一个明确可点击控件，
        # 且该控件恰好对应模型选择的 ID；任何额外控件或容器歧义都不猜。
        if not target.label or not target.label.strip():
            raise navigation._action_error(
                actions, "candidate_unsupported", operation_id, page
            )
        if len(candidates) != 1:
            raise navigation._action_error(
                actions, "candidate_ambiguous", operation_id, page
            )
    else:
        if target.label not in _ACKNOWLEDGMENT_LABELS:
            raise navigation._action_error(
                actions, "candidate_unsupported", operation_id, page
            )
        # 唯一性按新鲜弹窗原始节点判断：同组重叠的确认节点也必须计入，
        # 不能先过滤 ambiguous 候选项，否则会漏掉其它可能被点击的确认目标。
        if len(_acknowledgment_targets(dialog_roots)) != 1:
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
