"""兼容导出 BOSS 会话列表与聊天动作，内部按职责拆分到子模块。"""

from __future__ import annotations

import sys
import time
import types

from .._xml import (
    _all_labels, _field_by_marker, _has_system_marker, _parse_bounds,
    _resource_suffix, _row_bounds, _row_candidates, _system_marker_labels,
    _tree,
)
from ..types import (
    BossActionError, ConversationLocation, ListPage, MessageLocation, PageKind,
    PageState,
)
from . import (
    chat, filters, identity, list_parser, listing, locate, models, png, runtime,
    send,
)
from .chat import (
    _AGENCY_ROLE_MARKERS, _OPEN_CONFIRM_WAITS, _company_from_subtitle,
    _first_bounds, _header_text, _is_agency_subtitle, _message_direction,
    _message_labels, _message_nodes, _message_overlap, _message_type,
    _read_after_open_effect, _reusable_listing, _verify_chat_identity,
    _view_from_xml, open_conversation, read_conversation, scroll_conversation,
)
from .filters import (
    _FILTER_APPLY_MAX_READS, _FILTER_APPLY_POLL_INTERVAL,
    _FILTER_CLOSE_BACK_TIMEOUT_S, _FILTER_LABELS, _FILTER_OPEN_MAX_ATTEMPTS,
    _FILTER_PANEL_POLL_INTERVAL, _FILTER_PANEL_WAIT_SECONDS,
    _abandon_filter_panel, _filter_content_contradicts, _filter_failure,
    _filter_open_summary, _filter_panel_absent, _filter_retry_needed,
    _is_selected, _option_node, _recover_cancel_control, _retry_filter_point,
    _tap_control, _unique_control_point, _wait_for_filter_option,
    restore_conversation_filter, set_conversation_filter,
)
from .identity import (
    _conversation_overlap, conversation_identity, matches_conversation_ref,
)
from .list_parser import (
    _COUNT_RE, _TIME_RE, _badge, _boundary_evidence, _filter_active,
    _first_time, _list_page, _list_time, _mark_ambiguity,
    _marker_in_viewport, _summary_from_row, _visual_badge,
    parse_conversation_list,
)
from .listing import read_conversation_list, scroll_conversations
from .locate import _match_location, _short_key, locate_conversation, locate_message
from .models import (
    ConversationFilter, ConversationFilterMode, ConversationKind,
    ConversationRef, ConversationStartResult, ConversationSummary,
    ConversationView, Message, MessageDirection, MessageType, SendTextResult,
)
from .png import _PngFrame, _decode_png, _decode_png_rows, _red_pixels
from .runtime import (
    _error, _read_list_snapshot, _read_page, _remaining, _require_messages,
    _reusable_list_snapshot, _screenshot_pairs_with_xml, _swipe,
)
from .send import (
    _CONVERSATION_DIALOG_SETTLE_S, _added_message_indexes, _button_targets,
    _confirm_conversation_dialog, _edit_fields, _input_value,
    _matches_known_draft, _message_signature, _send_resource_bounds, _tap_node,
    _target_delivery_state, _validated_draft_hashes,
    _validated_optional_draft_hash, chat_input_draft_sha256, send_text,
    start_conversation,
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
