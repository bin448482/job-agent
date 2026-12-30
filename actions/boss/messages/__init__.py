"""兼容导出 BOSS 会话列表与聊天动作，内部按职责拆分到子模块。"""

from __future__ import annotations

import sys
import time as time
import types

from .._xml import (
    _all_labels as _all_labels, _field_by_marker as _field_by_marker,
    _has_system_marker as _has_system_marker, _parse_bounds as _parse_bounds,
    _resource_suffix as _resource_suffix, _row_bounds as _row_bounds,
    _row_candidates as _row_candidates,
    _system_marker_labels as _system_marker_labels, _tree as _tree,
)
from ..types import (
    BossActionError as BossActionError,
    ConversationLocation as ConversationLocation, ListPage as ListPage,
    MessageLocation as MessageLocation, PageKind as PageKind,
    PageState as PageState,
)
from . import (
    chat, filters, identity, list_parser, listing, locate, models, png, runtime,
    send,
)
from .chat import (
    _AGENCY_ROLE_MARKERS as _AGENCY_ROLE_MARKERS,
    _OPEN_CONFIRM_WAITS as _OPEN_CONFIRM_WAITS,
    _attach_adjacent_delivery_status as _attach_adjacent_delivery_status,
    _bubble_node as _bubble_node,
    _company_from_subtitle as _company_from_subtitle,
    _first_bounds as _first_bounds, _header_text as _header_text,
    _is_agency_subtitle as _is_agency_subtitle,
    _is_system_metadata_text as _is_system_metadata_text,
    _merge_delivery_status as _merge_delivery_status,
    _message_direction as _message_direction,
    _message_labels as _message_labels, _message_nodes as _message_nodes,
    _message_recycler as _message_recycler,
    _message_type as _message_type,
    _node_delivery_status as _node_delivery_status,
    _status_only_row_state as _status_only_row_state,
    _status_text_state as _status_text_state,
    _read_after_open_effect as _read_after_open_effect,
    _reusable_listing as _reusable_listing,
    _verify_chat_identity as _verify_chat_identity,
    _view_from_xml as _view_from_xml,
    _viewport_bounds as _viewport_bounds,
    open_conversation as open_conversation,
    read_conversation as read_conversation,
    scroll_conversation as scroll_conversation,
)
from .filters import (
    _FILTER_APPLY_MAX_READS as _FILTER_APPLY_MAX_READS,
    _FILTER_APPLY_POLL_INTERVAL as _FILTER_APPLY_POLL_INTERVAL,
    _FILTER_CLOSE_BACK_TIMEOUT_S as _FILTER_CLOSE_BACK_TIMEOUT_S,
    _FILTER_LABELS as _FILTER_LABELS,
    _FILTER_OPEN_MAX_ATTEMPTS as _FILTER_OPEN_MAX_ATTEMPTS,
    _FILTER_PANEL_POLL_INTERVAL as _FILTER_PANEL_POLL_INTERVAL,
    _FILTER_PANEL_WAIT_SECONDS as _FILTER_PANEL_WAIT_SECONDS,
    _abandon_filter_panel as _abandon_filter_panel,
    _filter_content_contradicts as _filter_content_contradicts,
    _filter_failure as _filter_failure,
    _filter_open_summary as _filter_open_summary,
    _filter_panel_absent as _filter_panel_absent,
    _filter_retry_needed as _filter_retry_needed,
    _is_selected as _is_selected, _option_node as _option_node,
    _recover_cancel_control as _recover_cancel_control,
    _retry_filter_point as _retry_filter_point,
    _reusable_before as _reusable_before,
    _tap_control as _tap_control,
    _unique_control_point as _unique_control_point,
    _wait_for_filter_option as _wait_for_filter_option,
    restore_conversation_filter as restore_conversation_filter,
    set_conversation_filter as set_conversation_filter,
)
from .identity import (
    _conversation_overlap as _conversation_overlap,
    conversation_identity as conversation_identity,
    matches_conversation_ref as matches_conversation_ref,
)
from .list_parser import (
    _COUNT_RE as _COUNT_RE, _TIME_RE as _TIME_RE, _badge as _badge,
    _boundary_evidence as _boundary_evidence, _filter_active as _filter_active,
    _first_time as _first_time, _list_page as _list_page,
    _list_time as _list_time, _mark_ambiguity as _mark_ambiguity,
    _marker_in_viewport as _marker_in_viewport,
    _screen_bounds as _screen_bounds,
    _search_box_at_list_top as _search_box_at_list_top,
    _summary_from_row as _summary_from_row, _visual_badge as _visual_badge,
    parse_conversation_list as parse_conversation_list,
)
from .listing import (
    read_conversation_list as read_conversation_list,
    scroll_conversations as scroll_conversations,
)
from .locate import (
    _match_location as _match_location, _short_key as _short_key,
    locate_conversation as locate_conversation,
    locate_message as locate_message,
)
from .models import (
    ConversationFilter as ConversationFilter,
    ConversationFilterMode as ConversationFilterMode,
    ConversationKind as ConversationKind, ConversationRef as ConversationRef,
    ConversationStartResult as ConversationStartResult,
    ConversationSummary as ConversationSummary,
    ConversationView as ConversationView, Message as Message,
    MessageDirection as MessageDirection, MessageType as MessageType,
    SendTextResult as SendTextResult,
)
from .png import (
    _PngFrame as _PngFrame, _decode_png as _decode_png,
    _decode_png_rows as _decode_png_rows, _red_pixels as _red_pixels,
)
from .runtime import (
    _error as _error, _read_list_snapshot as _read_list_snapshot,
    _read_page as _read_page, _remaining as _remaining,
    _require_messages as _require_messages,
    _reusable_list_snapshot as _reusable_list_snapshot,
    _screenshot_pairs_with_xml as _screenshot_pairs_with_xml,
    _swipe as _swipe,
)
from .send import (
    _CONVERSATION_DIALOG_SETTLE_S as _CONVERSATION_DIALOG_SETTLE_S,
    _added_message_indexes as _added_message_indexes,
    _button_targets as _button_targets,
    _confirm_conversation_dialog as _confirm_conversation_dialog,
    _edit_fields as _edit_fields, _input_value as _input_value,
    _matches_known_draft as _matches_known_draft,
    _message_signature as _message_signature,
    _send_resource_bounds as _send_resource_bounds, _tap_node as _tap_node,
    _target_delivery_state as _target_delivery_state,
    _validated_draft_hashes as _validated_draft_hashes,
    _validated_optional_draft_hash as _validated_optional_draft_hash,
    chat_input_draft_sha256 as chat_input_draft_sha256,
    chat_input_is_empty as chat_input_is_empty,
    send_text as send_text, start_conversation as start_conversation,
)

__all__ = [
    "ConversationFilterMode",
    "chat_input_draft_sha256",
    "ConversationFilter",
    "ConversationKind",
    "ConversationRef",
    "ConversationSummary",
    "ListPage",
    "Message",
    "MessageDirection",
    "MessageType",
    "ConversationView",
    "open_conversation",
    "read_conversation",
    "locate_message",
    "locate_conversation",
    "read_conversation_list",
    "scroll_conversation",
    "scroll_conversations",
    "set_conversation_filter",
    "restore_conversation_filter",
]

_SUBMODULES = (
    chat, filters, identity, list_parser, listing, locate, models, png, runtime,
    send,
)


class _MessagesPackage(types.ModuleType):
    """在兼容包上设置被替换的符号时同步已导入该名字的子模块，保持既有 patch 生效。"""

    def __setattr__(self, name: str, value: object) -> None:
        """写入包属性并将同名子模块引用同步为新值，保证内部调用看到同一替换。"""

        super().__setattr__(name, value)
        if name == "_SUBMODULES":
            return
        for module in _SUBMODULES:
            if name in module.__dict__:
                module.__dict__[name] = value


sys.modules[__name__].__class__ = _MessagesPackage
