"""为未读工作流恢复设计采集配对 UI 证据并执行单步弹窗确认。"""

from __future__ import annotations

import hashlib
import xml.etree.ElementTree as ET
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


def _candidate_id(
    identity: str, bounds: tuple[int, int, int, int]
) -> str:
    """按当前 XML 身份与边界生成不透明且可复现的候选 ID。"""

    payload = "|".join(
        (identity, str(bounds[0]), str(bounds[1]), str(bounds[2]), str(bounds[3]))
    )
    return "cand_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _candidates(ui_xml: str) -> tuple[ClickableCandidate, ...]:
    """仅从 XML 提取可见、启用且有有效边界的去重可点击候选。"""

    root = ET.fromstring(ui_xml)
    seen: dict[str, ClickableCandidate] = {}
    for node in root.iter():
        if node.attrib.get("clickable", "").casefold() != "true":
            continue
        if node.attrib.get("visible-to-user", "true").casefold() == "false":
            continue
        if node.attrib.get("enabled", "true").casefold() == "false":
            continue
        bounds = messages._parse_bounds(node.attrib.get("bounds"))
        if bounds is None:
            continue
        candidate_id = _candidate_id(_candidate_identity(node), bounds)
        if candidate_id in seen:
            continue
        seen[candidate_id] = ClickableCandidate(
            candidate_id=candidate_id,
            label=_candidate_label(node),
            bounds=bounds,
            resource_id=node.attrib.get("resource-id", "").strip() or None,
            class_name=node.attrib.get("class", "").strip() or None,
        )
    return tuple(seen.values())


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
        candidates=_candidates(ui_xml),
    )


def acknowledge_dialog(
    actions: BossActions,
    candidate_id: str,
    *,
    deadline: float,
    operation_id: str,
) -> DialogAcknowledgmentResult:
    """按新鲜 UI 中唯一“知道了”候选点击一次并重读页面，失败前不点击。"""

    if not isinstance(candidate_id, str) or not candidate_id.strip():
        raise ValueError("candidate_id must be a non-empty string")

    page, ui_xml = navigation._read_page(
        actions, deadline=deadline, operation_id=operation_id
    )
    if page.kind != PageKind.DIALOG or ui_xml is None:
        raise navigation._action_error(
            actions, "not_dialog_page", operation_id, page
        )

    candidates = _candidates(ui_xml)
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
    if target.label not in _ACKNOWLEDGMENT_LABELS:
        raise navigation._action_error(
            actions, "candidate_unsupported", operation_id, page
        )
    acknowledgments = [
        item for item in candidates if item.label in _ACKNOWLEDGMENT_LABELS
    ]
    if len(acknowledgments) != 1:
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
