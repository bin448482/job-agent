"""运行当前聊天顶部入口的单次点击或显式取消，并保存配对脱敏证据。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from actions.boss import BossActionError
from workflows import monitor

if TYPE_CHECKING:
    from actions.boss import BossActions, ChatShortcutResult, RecoveryEvidence


def _write_atomic(path: Path, data: bytes) -> None:
    """原子写入单份本地证据，避免中断留下半个文件。"""

    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    temporary.replace(path)


def _evidence_ref(
    root: Path,
    evidence: RecoveryEvidence | None,
    *,
    operation_id: str,
    sequence: int,
    stage: str,
) -> str | None:
    """在忽略目录保存页面/XML/截图；没有证据时不伪造引用。"""

    if evidence is None:
        return None
    safe_operation = "".join(
        character for character in operation_id if character.isalnum() or character in "-_"
    )
    safe_stage = "".join(
        character for character in stage if character.isalnum() or character in "-_"
    )
    if not safe_operation or not safe_stage:
        raise ValueError("evidence reference is invalid")
    relative = f"{safe_operation}/{sequence:03d}-{safe_stage}"
    directory = root / relative
    directory.mkdir(parents=True, exist_ok=True)
    _write_atomic(directory / "ui.xml", evidence.ui_xml.encode("utf-8"))
    _write_atomic(directory / "screen.png", evidence.screenshot)
    foreground = {
        "page_kind": evidence.page.kind.value,
        "package": evidence.page.package,
        "activity": evidence.page.activity,
        "markers": list(evidence.page.markers),
    }
    _write_atomic(
        directory / "foreground.json",
        json.dumps(foreground, ensure_ascii=False, indent=2).encode("utf-8"),
    )
    return relative


def _payload(
    result: ChatShortcutResult,
    *,
    operation_id: str,
    before_ref: str | None,
    after_ref: str | None,
) -> dict[str, Any]:
    """把动作结果压缩为不含聊天正文、控件标签或身份字段的摘要。"""

    return {
        "workflow": "chat_shortcut",
        "operation_id": operation_id,
        "status": result.status,
        "action": result.action,
        "reason": result.reason,
        "clicks": result.clicks,
        "identity": result.identity,
        "conversation_key": result.conversation_key,
        "page_before": result.page_before.kind.value,
        "page_after": result.page_after.kind.value if result.page_after else None,
        "evidence": {"before": before_ref, "after": after_ref},
    }


def run_chat_shortcut(
    actions: BossActions,
    *,
    action: str,
    operation_id: str,
    evidence_root: str | Path,
    timeout_s: float,
    expected_conversation: str | None = None,
) -> dict[str, Any]:
    """执行一次入口点击或取消预览，保存前后证据并返回脱敏摘要。"""

    root = Path(evidence_root)
    journal = monitor.journal_for(operation_id)
    step = "cancel" if action == "cancel" else (
        "confirm_resume" if action == "confirm-resume" else f"tap_{action}"
    )
    journal.emit("step.start", step=step, action=action, status="running")
    try:
        if action == "cancel":
            result = actions.cancel_chat_shortcut(
                timeout_s=timeout_s, expected_conversation=expected_conversation
            )
        elif action == "confirm-resume":
            result = actions.confirm_chat_shortcut("resume", timeout_s=timeout_s)
        else:
            result = actions.tap_chat_shortcut(action, timeout_s=timeout_s)
    except BossActionError as error:
        status = "unknown" if error.effect_may_have_occurred else "failed"
        journal.emit(
            "step.end", step=step, action=action,
            status=status,
            error_code=error.reason,
        )
        monitor.emit_summary(
            journal, "chat_shortcut", status=status, reason=error.reason,
            counts={"clicks": None},
        )
        return {
            "workflow": "chat_shortcut",
            "operation_id": operation_id,
            "status": status,
            "action": action,
            "reason": error.reason,
            "clicks": None,
            "identity": None,
            "conversation_key": None,
            "page_before": error.page.kind.value if error.page else None,
            "page_after": None,
            "evidence": {"before": None, "after": None},
        }

    before_ref = _evidence_ref(
        root, result.before, operation_id=operation_id, sequence=1,
        stage=f"before-{action}",
    )
    after_ref = _evidence_ref(
        root, result.after, operation_id=operation_id, sequence=2,
        stage=f"after-{action}",
    )
    journal.emit(
        "step.end", step=step, action=action, status=result.status,
        count=result.clicks if isinstance(result.clicks, int) else None,
    )
    monitor.emit_summary(
        journal, "chat_shortcut", status=result.status, reason=result.reason,
        counts={"clicks": result.clicks},
    )
    return _payload(
        result, operation_id=operation_id,
        before_ref=before_ref, after_ref=after_ref,
    )


__all__ = ["run_chat_shortcut"]
