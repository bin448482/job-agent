"""Dataclass representations of the job-agent SQLite records."""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from datetime import date, datetime, timedelta, timezone
from typing import Any, ClassVar, Mapping, TypeVar

# 全库时间列统一使用 +08:00；固定偏移避免依赖运行主机的本地时区。
LOCAL_TZ = timezone(timedelta(hours=8))


def now_local() -> datetime:
    """Return the shared timezone-aware clock used for persisted timestamps."""

    return datetime.now(LOCAL_TZ)


def now_local_iso() -> str:
    """Return the shared sortable ISO-8601 timestamp with a +08:00 offset."""

    return now_local().isoformat(timespec="seconds")


def _now() -> str:
    """Return the shared +08:00 timestamp suitable for SQLite TEXT columns."""
    return now_local_iso()


ModelT = TypeVar("ModelT", bound="ModelMixin")


class ModelMixin:
    """Provide serialization helpers shared by every database model."""

    TABLE_NAME: ClassVar[str]
    PRIMARY_KEY: ClassVar[str]
    BOOL_FIELDS: ClassVar[frozenset[str]] = frozenset()

    def as_dict(self) -> dict[str, Any]:
        """Serialize the model using database column names and JSON-friendly values."""
        result = asdict(self)
        for key, value in result.items():
            if isinstance(value, (datetime, date)):
                result[key] = value.isoformat()
        return result

    @classmethod
    def from_dict(cls: type[ModelT], data: Mapping[str, Any]) -> ModelT:
        """Build a model from a row mapping, ignoring columns unknown to the model."""
        names = {field.name for field in fields(cls)}
        values = {name: data[name] for name in names if name in data}
        for name in cls.BOOL_FIELDS:
            if name in values and values[name] is not None:
                values[name] = bool(values[name])
        return cls(**values)


@dataclass
class Job(ModelMixin):
    """A deduplicated job listing observed on a recruiting platform."""

    TABLE_NAME: ClassVar[str] = "jobs"
    PRIMARY_KEY: ClassVar[str] = "id"
    BOOL_FIELDS: ClassVar[frozenset[str]] = frozenset({"detail_complete"})

    id: int | None = None
    dedupe_key: str | None = None
    platform: str | None = None
    platform_job_id: str | None = None
    title: str | None = None
    salary: str | None = None
    company: str | None = None
    location: str | None = None
    recruiter: str | None = None
    detail_text: str | None = None
    detail_complete: bool = False
    source_item: str | None = None
    first_seen_at: str = ""
    last_seen_at: str = ""
    last_opened_at: str | None = None
    continue_clicked_at: str | None = None
    communication_note: str | None = None
    created_at: str | None = None
    updated_at: str | None = None

    def __post_init__(self) -> None:
        """Fill the observation timestamps when a caller creates a new job."""
        now = _now()
        if not self.first_seen_at:
            self.first_seen_at = now
        if not self.last_seen_at:
            self.last_seen_at = self.first_seen_at


@dataclass
class JobListingAlias(ModelMixin):
    """A platform-specific listing label that resolves to a canonical job."""

    TABLE_NAME: ClassVar[str] = "job_listing_aliases"
    PRIMARY_KEY: ClassVar[str] = "alias_key"

    alias_key: str | None = None
    listing_title: str | None = None
    listing_company: str | None = None
    platform: str | None = None
    job_id: int | None = None
    created_at: str | None = None
    updated_at: str | None = None


@dataclass
class JobDiscovery(ModelMixin):
    """One observation of a job in a list, tab, recommendation, or manual flow."""

    TABLE_NAME: ClassVar[str] = "job_discoveries"
    PRIMARY_KEY: ClassVar[str] = "id"

    id: int | None = None
    job_id: int | None = None
    operation_id: str | None = None
    discovered_at: str = ""
    source: str | None = None
    created_at: str | None = None

    def __post_init__(self) -> None:
        """Use the current UTC time when discovery time is omitted."""
        if not self.discovered_at:
            self.discovered_at = _now()


@dataclass
class HRConversation(ModelMixin):
    """The latest observed state and draft text for one HR conversation."""

    TABLE_NAME: ClassVar[str] = "hr_conversations"
    PRIMARY_KEY: ClassVar[str] = "conversation_key"

    conversation_key: str | None = None
    platform: str | None = None
    contact_name: str | None = None
    company: str | None = None
    position: str | None = None
    recruiter_id: str | None = None
    job_id: int | None = None
    last_intent: str | None = None
    last_inbound_text: str | None = None
    last_outgoing_text: str | None = None
    last_outgoing_at: str | None = None
    pending_outgoing_text: str | None = None
    pending_outgoing_at: str | None = None
    created_at: str = ""
    updated_at: str = ""
    last_read_at: str | None = None

    def __post_init__(self) -> None:
        """Fill conversation creation and update timestamps when omitted."""
        now = _now()
        if not self.created_at:
            self.created_at = now
        if not self.updated_at:
            self.updated_at = self.created_at


@dataclass
class HRMessage(ModelMixin):
    """A single inbound, outbound, system, or unknown HR message."""

    TABLE_NAME: ClassVar[str] = "hr_messages"
    PRIMARY_KEY: ClassVar[str] = "id"

    id: int | None = None
    message_key: str | None = None
    conversation_key: str | None = None
    platform: str | None = None
    direction: str = "unknown"
    message_type: str = "unknown"
    content: str | None = None
    classification: str | None = None
    reason_code: str | None = None
    observed_at: str = ""
    message_index: int | None = None
    created_at: str | None = None
    updated_at: str | None = None

    def __post_init__(self) -> None:
        """Use the current UTC time when the observed timestamp is omitted."""
        if not self.observed_at:
            self.observed_at = _now()


@dataclass
class WorkflowDecision(ModelMixin):
    """An externally supplied decision and its authorization/execution result."""

    TABLE_NAME: ClassVar[str] = "workflow_decisions"
    PRIMARY_KEY: ClassVar[str] = "id"
    BOOL_FIELDS: ClassVar[frozenset[str]] = frozenset({"authorized", "action_taken"})

    id: int | None = None
    operation_id: str | None = None
    workflow_id: str | None = None
    decision_type: str | None = None
    subject_type: str | None = None
    subject_key: str | None = None
    decision_value: str | None = None
    authorized: bool = False
    authorization_note: str | None = None
    action_taken: bool = False
    action_result: str | None = None
    action_at: str | None = None
    created_at: str = ""
    updated_at: str = ""

    def __post_init__(self) -> None:
        """Fill decision timestamps when omitted."""
        now = _now()
        if not self.created_at:
            self.created_at = now
        if not self.updated_at:
            self.updated_at = self.created_at


@dataclass
class OperationRecord(ModelMixin):
    """The durable entry and final summary for one workflow operation."""

    TABLE_NAME: ClassVar[str] = "operation_records"
    PRIMARY_KEY: ClassVar[str] = "operation_id"

    operation_id: str | None = None
    platform: str | None = None
    workflow_id: str | None = None
    worker_id: str | None = None
    started_at: str = ""
    ended_at: str | None = None
    action_count: int = 0
    decisions_count: int = 0
    final_status: str | None = None
    final_reason: str | None = None
    error_detail: str | None = None
    created_at: str | None = None

    def __post_init__(self) -> None:
        """Use the current UTC time when an operation start is omitted."""
        if not self.started_at:
            self.started_at = _now()


@dataclass
class TraceRecord(ModelMixin):
    """One device, UI, screenshot, or OCR call captured for an operation."""

    TABLE_NAME: ClassVar[str] = "trace_records"
    PRIMARY_KEY: ClassVar[str] = "id"

    id: int | None = None
    trace_id: str | None = None
    operation_id: str | None = None
    action_name: str | None = None
    device_call_type: str | None = None
    device_call_command: str | None = None
    device_response: str | None = None
    status: str = "unknown"
    error_code: str | None = None
    error_msg: str | None = None
    result_data: str | None = None
    page_kind: str | None = None
    page_snapshot: str | None = None
    executed_at: str = ""
    duration_ms: int | None = None
    created_at: str | None = None

    def __post_init__(self) -> None:
        """Use the current UTC time when a trace execution time is omitted."""
        if not self.executed_at:
            self.executed_at = _now()


@dataclass
class PageSnapshot(ModelMixin):
    """A serialized page state and optional screenshot path for offline review."""

    TABLE_NAME: ClassVar[str] = "page_snapshots"
    PRIMARY_KEY: ClassVar[str] = "id"

    id: int | None = None
    trace_id: str | None = None
    operation_id: str | None = None
    platform: str | None = None
    page_kind: str | None = None
    page_state_json: str | None = None
    screenshot_path: str | None = None
    captured_at: str = ""
    created_at: str | None = None

    def __post_init__(self) -> None:
        """Use the current UTC time when capture time is omitted."""
        if not self.captured_at:
            self.captured_at = _now()


# A stable export for callers that want to register all models at once.
MODEL_TYPES = (
    Job,
    JobListingAlias,
    JobDiscovery,
    HRConversation,
    HRMessage,
    WorkflowDecision,
    OperationRecord,
    TraceRecord,
    PageSnapshot,
)

