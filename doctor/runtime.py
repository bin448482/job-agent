"""Classify narrowly scoped, safe recovery options for active workflows."""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class RuntimeDiagnosis:
    """Describe whether a known runtime failure admits one read-only recovery."""

    classification: str
    recovery_action: str | None
    reason: str

    def to_dict(self) -> dict[str, str | None]:
        """Return a JSON-ready diagnosis containing only stable codes."""

        return asdict(self)


def diagnose_runtime_fault(
    *,
    stage: str,
    reason: str,
    effect_may_have_occurred: bool,
    attempts: int,
) -> RuntimeDiagnosis:
    """Allow one list-state reread only for known side-effect-free read failures."""

    if (
        stage == "read_conversation_list"
        and reason in {"timeout", "invalid_page"}
        and effect_may_have_occurred is False
        and attempts == 0
    ):
        return RuntimeDiagnosis("recoverable_read_failure", "reread_messages_state", reason)
    return RuntimeDiagnosis("stop_without_replay", None, reason)


__all__ = ["RuntimeDiagnosis", "diagnose_runtime_fault"]
