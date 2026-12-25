"""提供未读 HR 图顶部动作节点的纯判定、解析与结果整理 helper。"""

from __future__ import annotations

import hashlib
import json
from typing import Any


def decision_context_digest(capture: dict[str, Any], prefetch: dict[str, Any] | None) -> str:
    """按模型所见快照字段计算决定上下文摘要，供跨运行复用判断。"""

    model_context = [capture.get(key) for key in (
        "history_messages", "messages", "scope", "latest_tail_visible",
        "history_start_visible", "missing_or_truncated",
    )]
    if prefetch is not None and isinstance(prefetch.get("material"), dict):
        model_context.append(prefetch["material"])
    return hashlib.sha256(json.dumps(model_context, sort_keys=True).encode()).hexdigest()


def review_capture_ref(
    operation_id: str, sequence: int, review_point: str, stage: str, label: str,
) -> str:
    """按操作、标签和当前证据序号构造稳定的审核引用。"""

    digest = hashlib.sha256(label.encode("utf-8")).hexdigest()[:16]
    return (
        f"{operation_id[:48]}:{digest}:{review_point}:{stage}:"
        f"{sequence}"
    )


def review_payload(
    *, review_point: str, stage: str, label: str, result: Any,
) -> dict[str, Any]:
    """把视觉结果整理为可写审核记录的脱敏字段；不含聊天正文。"""

    return {
        "review_point": review_point,
        "stage": stage,
        "label": label,
        "status": result.status,
        "route": result.route,
        "reason": result.reason,
        "frames": [list(item) for item in result.frames],
        "image_bytes": result.image_bytes,
        "observed_page": (
            result.observation.observed_page if result.observation else None
        ),
        "identity": result.observation.identity if result.observation else None,
    }


def top_entry_states(labels: dict[str, str]) -> dict[str, dict[str, str]]:
    """把结构 XML 标签分类整理为顶部入口状态缓存。"""

    return {
        key: {"status": value, "route": "proceed" if value == "executable" else "skip",
              "action": "execute" if value == "executable" else "skip",
              "control_state": "enabled" if value == "executable" else value}
        for key, value in labels.items()
    }


def review_entry_states(entries: Any) -> dict[str, dict[str, str]]:
    """把视觉审核返回的入口列表整理为按控件键索引的状态缓存。"""

    return {
        entry.control_key: {
            "status": entry.status, "route": entry.route, "action": entry.action,
            "control_state": entry.control_state,
        }
        for entry in entries
    }


def top_entries_determinate(labels: dict[str, str]) -> bool:
    """三个顶部入口均由结构 XML 给出明确状态时视为可确定。"""

    return all(value != "unknown" for value in labels.values())


def top_entry_result_entries(states: dict[str, dict[str, str]]) -> dict[str, str]:
    """仅保留顶部入口状态枚举，供图状态记录。"""

    return {key: value["status"] for key, value in states.items()}


def unconfirmed_top_entries_result(kind: str) -> dict[str, Any]:
    """构造联合审核未确认时保留现场并跳过会话的结果。"""

    return {
        "stage": f"{kind}_action", f"{kind}_state": "unknown",
        "skip_conversation": True, "preserve_pending": True,
        "pending_finish_result": "needs_review",
    }


def top_action_state_result(kind: str, state: str) -> dict[str, Any]:
    """构造顶部动作的阶段与状态结果。"""

    return {"stage": f"{kind}_action", f"{kind}_state": state}


def top_action_unknown_result(kind: str) -> dict[str, Any]:
    """构造顶部动作 unknown 后跳过会话的结果，不重放已发生的动作。"""

    return {
        "stage": f"{kind}_action", f"{kind}_state": "unknown",
        "skip_conversation": True, "pending_finish_result": "unknown",
    }


def structural_top_confirmed(state: Any, frame: Any, classify_top_entry_labels: Any) -> bool:
    """以 XML 标签和已执行记录确认三个入口，避免视觉模型被简历旧标签误导。

    微信/电话必须是请求中或已完成；简历标签在已发送后仍显示「发简历」，因此
    只要本次简历记录为 performed/already_done，就允许其保持可操作标签。
    """

    xml = getattr(frame, "ui_xml", None)
    if not isinstance(xml, str) or not xml:
        return False
    labels = classify_top_entry_labels(xml)
    for kind, status in labels.items():
        if status in {"requested", "done"}:
            continue
        if (kind == "resume" and status == "executable"
                and state.get("resume_state") in {"performed", "already_done"}):
            continue
        return False
    return True
