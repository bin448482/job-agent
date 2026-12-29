"""兼容入口：重新导出拆分后的 workflows.records 全部原模块可见符号。"""

from __future__ import annotations

import hashlib as hashlib
import json as json
import os as os
import sqlite3 as sqlite3
import tempfile as tempfile
import uuid as uuid

from contextlib import nullcontext as nullcontext
from dataclasses import dataclass as dataclass, replace as replace
from datetime import datetime as datetime, timedelta as timedelta
from pathlib import Path as Path, PureWindowsPath as PureWindowsPath
from typing import Any as Any, Literal as Literal, TYPE_CHECKING as TYPE_CHECKING
from database.models import (
    HRConversation as HRConversation,
    HRMessage as HRMessage,
    Job as Job,
    JobDiscovery as JobDiscovery,
    JobListingAlias as JobListingAlias,
    LOCAL_TZ as LOCAL_TZ,
    OperationRecord as OperationRecord,
    WorkflowDecision as WorkflowDecision,
    now_local as now_local,
    now_local_iso as now_local_iso,
)
from database.queries import (
    InboxQueryError as InboxQueryError,
    boss_conversation_key as boss_conversation_key,
    has_unresolved_inbox_send as has_unresolved_inbox_send,
    insert_model as insert_model,
    transaction as transaction,
)
from ..context import RunContext as RunContext
from ..decision import WorkflowDecision as HRWorkflowDecision  # noqa: F401
if TYPE_CHECKING:
    from actions.boss.messages import ConversationRef as ConversationRef

from .common import (
    WORKFLOW_ID as WORKFLOW_ID,
    HR_WORKFLOW_ID as HR_WORKFLOW_ID,
    _IDENTITY_FIELDS as _IDENTITY_FIELDS,
    _HR_RECORD_VERSION as _HR_RECORD_VERSION,
    VerifiedOutbound as VerifiedOutbound,
    RecordError as RecordError,
    _normalized as _normalized,
    _identity_payload as _identity_payload,
    _identity_key as _identity_key,
    _listing_alias_key as _listing_alias_key,
    _require_capture_subject_type as _require_capture_subject_type,
    require_hr_capture_schema as require_hr_capture_schema,
    _validate_record_key as _validate_record_key,
    _record_json as _record_json,
    _decode_record_json as _decode_record_json,
    _decision_for_update as _decision_for_update,
    _inject_device_evidence as _inject_device_evidence,
    _append_decision_transition as _append_decision_transition,
    _begin_immediate as _begin_immediate,
    _conversation_key_text as _conversation_key_text,
    _contact_conversation_key as _contact_conversation_key,
    _job_conversation_key as _job_conversation_key,
    _preview_conversation_key as _preview_conversation_key,
    _valid_sha256_digest as _valid_sha256_digest,
)
from .operations import (
    create_operation as create_operation,
    create_hr_operation as create_hr_operation,
    _hr_operation_platform as _hr_operation_platform,
    _hr_conversation as _hr_conversation,
    _hr_evidence as _hr_evidence,
    latest_open_operation as latest_open_operation,
    ensure_root_operation as ensure_root_operation,
    pending_operation_ids as pending_operation_ids,
    finalize_operation as finalize_operation,
)
from .holds import (
    GRAPH_ACTION_DECISION as GRAPH_ACTION_DECISION,
    _GRAPH_ACTION_SUBJECT_TYPES as _GRAPH_ACTION_SUBJECT_TYPES,
    _GRAPH_ACTION_STATES as _GRAPH_ACTION_STATES,
    UNREAD_TOP_ENTRY_ACTION_TYPES as UNREAD_TOP_ENTRY_ACTION_TYPES,
    GraphActionLease as GraphActionLease,
    _connection_main_path as _connection_main_path,
    GraphActionHold as GraphActionHold,
    acquire_device_hold as acquire_device_hold,
    acquire_graph_action_hold as acquire_graph_action_hold,
    _lease_from_row as _lease_from_row,
    _graph_action_state as _graph_action_state,
    reserve_graph_action as reserve_graph_action,
    latest_root_graph_action as latest_root_graph_action,
    latest_graph_action_states as latest_graph_action_states,
    unresolved_root_graph_action as unresolved_root_graph_action,
    record_graph_action_result as record_graph_action_result,
    mark_graph_action_inflight as mark_graph_action_inflight,
    graph_action_frame_reference as graph_action_frame_reference,
    graph_action_counts as graph_action_counts,
)
from .cleanup import (
    REJECTED_DELETE_DECISION as REJECTED_DELETE_DECISION,
    _REJECTED_DELETE_RESULTS as _REJECTED_DELETE_RESULTS,
    save_rejected_delete as save_rejected_delete,
    MESSAGE_CLEANUP_WORKFLOW_ID as MESSAGE_CLEANUP_WORKFLOW_ID,
    _MESSAGE_CLEANUP_DECISION as _MESSAGE_CLEANUP_DECISION,
    _MESSAGE_CLEANUP_RESULTS as _MESSAGE_CLEANUP_RESULTS,
    _MESSAGE_CLEANUP_BLOCKING as _MESSAGE_CLEANUP_BLOCKING,
    MessageCleanupLease as MessageCleanupLease,
    _message_cleanup_state as _message_cleanup_state,
    reserve_message_cleanup as reserve_message_cleanup,
    record_message_cleanup_result as record_message_cleanup_result,
)
from .capture import (
    _RECORDED_OUTBOUND_CLASSIFICATIONS as _RECORDED_OUTBOUND_CLASSIFICATIONS,
    _save_hr_message as _save_hr_message,
    save_hr_capture as save_hr_capture,
    capture_conversation_key as capture_conversation_key,
    load_hr_capture as load_hr_capture,
    load_hr_decision_material as load_hr_decision_material,
    save_visual_review as save_visual_review,
    latest_hr_reply as latest_hr_reply,
    known_auto_draft_hashes as known_auto_draft_hashes,
    previous_hr_decision as previous_hr_decision,
    hr_evidence as hr_evidence,
    hr_reply_state as hr_reply_state,
)
from .followups import (
    save_hr_followup as save_hr_followup,
    save_unknown_action_followup as save_unknown_action_followup,
    _hr_followup_for_update as _hr_followup_for_update,
    _followup_transition as _followup_transition,
    _begin_hr_followup_write as _begin_hr_followup_write,
    record_hr_followup_verification as record_hr_followup_verification,
    close_stale_followups_after_hr_rejection as close_stale_followups_after_hr_rejection,
    resolve_hr_followup as resolve_hr_followup,
    resolve_unknown_followup as resolve_unknown_followup,
    mark_followup_superseded as mark_followup_superseded,
    reserve_hr_followup_reply as reserve_hr_followup_reply,
    record_hr_followup_reply_result as record_hr_followup_reply_result,
    _validate_relative_evidence_ref as _validate_relative_evidence_ref,
    _validate_not_sent_verification as _validate_not_sent_verification,
    confirm_hr_followup_reply_not_sent as confirm_hr_followup_reply_not_sent,
    _validate_sent_verification as _validate_sent_verification,
    confirm_hr_followup_reply_sent as confirm_hr_followup_reply_sent,
    _store_followup_reply_outbound as _store_followup_reply_outbound,
    _validate_followup_outbound as _validate_followup_outbound,
    _same_followup_outbound as _same_followup_outbound,
    _close_followups_after_reply as _close_followups_after_reply,
    latest_outbound_for_message as latest_outbound_for_message,
    reconcile_pending_followups_after_outbound as reconcile_pending_followups_after_outbound,
    conversation_already_answered as conversation_already_answered,
    conversation_last_message_answered as conversation_last_message_answered,
    _ATTACHMENT_CONTACT_REASONS as _ATTACHMENT_CONTACT_REASONS,
    _matched_attachment_contact_parameters as _matched_attachment_contact_parameters,
    holding_recovery_reply_scope as holding_recovery_reply_scope,
    _attachment_holding_recovery_state as _attachment_holding_recovery_state,
    pending_attachment_holding_recovery as pending_attachment_holding_recovery,
    prepare_attachment_holding_recovery as prepare_attachment_holding_recovery,
    pending_hr_followup_count as pending_hr_followup_count,
    _validate_verified_outbound as _validate_verified_outbound,
    _same_verified_outbound as _same_verified_outbound,
)
from .hr_replies import (
    save_hr_decision as save_hr_decision,
    reserve_hr_reply as reserve_hr_reply,
    record_hr_reply_result as record_hr_reply_result,
    reconcile_hr_reply_unknown as reconcile_hr_reply_unknown,
)
from .checkpoint import (
    save_unread_checkpoint as save_unread_checkpoint,
    latest_unread_checkpoint as latest_unread_checkpoint,
    latest_unread_checkpoint_any as latest_unread_checkpoint_any,
    resolve_unread_checkpoint as resolve_unread_checkpoint,
    _fill_conversation_blanks as _fill_conversation_blanks,
    register_boss_hr as register_boss_hr,
)
from .discovery import (
    save_unread_observation as save_unread_observation,
    unresolved_unread_discoveries as unresolved_unread_discoveries,
    finish_unread_discovery as finish_unread_discovery,
    unknown_reply_send_reply_text as unknown_reply_send_reply_text,
    commit_hr_capture as commit_hr_capture,
)
from .unread_reconcile import (
    _reconcile_unknown_top_action as _reconcile_unknown_top_action,
    reconcile_unknown_unread_resume as reconcile_unknown_unread_resume,
    reconcile_unknown_unread_action as reconcile_unknown_unread_action,
    _validate_reply_send_verification as _validate_reply_send_verification,
    _reconcile_reply_send_graph_action as _reconcile_reply_send_graph_action,
    _reconcile_reply_send_discovery as _reconcile_reply_send_discovery,
    reconcile_unknown_unread_reply_send as reconcile_unknown_unread_reply_send,
)
from .jobs import (
    JOB_MATCH_SKIP_REASON as JOB_MATCH_SKIP_REASON,
    DUPLICATE_GREETING_VERIFIED_REASON as DUPLICATE_GREETING_VERIFIED_REASON,
    DUPLICATE_JOB_CONVERSATION_REASON as DUPLICATE_JOB_CONVERSATION_REASON,
    DUPLICATE_JOB_SKIP_REASONS as DUPLICATE_JOB_SKIP_REASONS,
    DUPLICATE_JOB_DECISION as DUPLICATE_JOB_DECISION,
    JOB_ROLE_FILTER_DECISION as JOB_ROLE_FILTER_DECISION,
    ROLE_MISMATCH_SKIP_REASON as ROLE_MISMATCH_SKIP_REASON,
    ROLE_UNCERTAIN_SKIP_REASON as ROLE_UNCERTAIN_SKIP_REASON,
    ROLE_FIT_SKIP_REASONS as ROLE_FIT_SKIP_REASONS,
    unresolved_job_decisions as unresolved_job_decisions,
    completed_at_local_day as completed_at_local_day,
    cooldown_remaining_seconds as cooldown_remaining_seconds,
    _resolve_job_id as _resolve_job_id,
    save_job_discovery as save_job_discovery,
    save_job_detail as save_job_detail,
    _identity_conversation_key as _identity_conversation_key,
    _decision_payload_conversation_key as _decision_payload_conversation_key,
    _other_job_greeting_sets as _other_job_greeting_sets,
    duplicate_job_skip_reason as duplicate_job_skip_reason,
    record_duplicate_job_skip as record_duplicate_job_skip,
    record_role_fit_skip as record_role_fit_skip,
    job_decision_state as job_decision_state,
    create_decision as create_decision,
    finish_decision as finish_decision,
    unknown_conversation_start_decisions as unknown_conversation_start_decisions,
    _conversation_start_recovery_state as _conversation_start_recovery_state,
    conversation_start_recovery_status as conversation_start_recovery_status,
    converge_unknown_conversation_start as converge_unknown_conversation_start,
    conversation_key_for_ref as conversation_key_for_ref,
    save_conversation_start as save_conversation_start,
    save_sent_greeting as save_sent_greeting,
)
