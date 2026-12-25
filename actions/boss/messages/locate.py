"""在列表和聊天视口内只读定位会话或消息。"""

from __future__ import annotations

import time
from dataclasses import replace
from hashlib import sha256
from typing import TYPE_CHECKING

from ..types import (
    BossActionError, ConversationLocation, ListPage, MessageLocation, PageKind,
)
from .chat import _verify_chat_identity, _view_from_xml
from .identity import matches_conversation_ref
from .listing import scroll_conversations
from .models import ConversationRef, ConversationSummary
from .runtime import _read_list_snapshot, _read_page

if TYPE_CHECKING:
    from ..actions import BossActions


def _short_key(value: str) -> str:
    """把查找目标折叠为不可逆短哈希，便于引用而不泄漏正文。"""

    return sha256(value.encode("utf-8")).hexdigest()[:16]


def locate_message(
    actions: BossActions,
    *,
    ref: ConversationRef | None = None,
    message_key: str | None = None,
    content: str | None = None,
    deadline: float,
    operation_id: str,
) -> MessageLocation:
    """在当前聊天视口只读定位一条消息，不点击、不滚动、不发送、不写库。

    先读取当前页面，必须识别为 ``PageKind.CHAT``，否则返回
    ``status="unsupported_page"`` 且零点击；``ref`` 非空时按既有
    ``_verify_chat_identity`` 核对会话身份，不符返回
    ``status="identity_mismatch"``（或 ``identity_unavailable``）。查找优先级为
    ``message_key`` 高于 ``content``：``message_key`` 按消息显式 ID 精确匹配，
    ``content`` 按裁剪后完全相等匹配（不是子串）。唯一命中返回
    ``status="found"``；多条命中返回 ``status="ambiguous"`` 并给出
    ``matched_count``，不挑一条；未命中返回 ``status="not_found"``。两者都为空时
    只按页面/身份返回 ``status="found"`` 且 ``message=None``。本函数不猜测坐标、
    不滚动重试、不重复读取。
    """

    if ref is not None and not isinstance(ref, ConversationRef):
        raise ValueError("ref must be a ConversationRef or None")
    if message_key is not None and (
        not isinstance(message_key, str) or not message_key.strip()
    ):
        raise ValueError("message_key must be a non-empty string or None")
    if content is not None and (not isinstance(content, str) or not content.strip()):
        raise ValueError("content must be a non-empty string or None")
    page, xml = _read_page(actions, deadline, operation_id)
    if page.kind != PageKind.CHAT or xml is None:
        return MessageLocation("unsupported_page", page, None)
    if ref is not None:
        try:
            _verify_chat_identity(actions, xml, ref, page, operation_id)
        except BossActionError as error:
            return MessageLocation(error.reason, page, None)
    view = _view_from_xml(page, xml, ref)
    if message_key is None and content is None:
        # 只证明当前页面与（可选）身份，不声称定位到具体消息。
        return MessageLocation("found", page, None)
    if message_key is not None:
        target = message_key.strip()
        matches = tuple(
            message for message in view.messages
            if (message.message_id or "").strip() == target
        )
        query_key = message_key
    else:
        target = content.strip()
        matches = tuple(
            message for message in view.messages
            if (message.content or "").strip() == target
        )
        query_key = content
    if not matches:
        return MessageLocation("not_found", page, None)
    if len(matches) > 1:
        return MessageLocation("ambiguous", page, None, matched_count=len(matches))
    return MessageLocation(
        "found", page, matches[0], matched_count=1, target_key=_short_key(query_key),
    )


def _match_location(
    listing: ListPage[ConversationSummary], ref: ConversationRef
) -> ConversationLocation | None:
    """在当前视口按身份判定唯一/多行命中；无命中返回 None。"""

    matches = tuple(
        item for item in listing.items if matches_conversation_ref(item, ref)
    )
    if not matches:
        return None
    if len(matches) > 1:
        return ConversationLocation(
            "ambiguous", listing.page, None, matched_count=len(matches),
        )
    return ConversationLocation("found", listing.page, matches[0], matched_count=1)


def locate_conversation(
    actions: BossActions,
    *,
    ref: ConversationRef,
    deadline: float,
    operation_id: str,
) -> ConversationLocation:
    """在消息列表按会话身份只读定位唯一一行，不点击、不打开、不发送、不写库。

    先读取一次当前列表：非消息页返回 ``status="unsupported_page"``，且不开始翻页
    （零点、零滚动）。当前页唯一命中直接返回 ``found``；同一视口命中多行返回
    ``ambiguous`` 并给出 ``matched_count``，不挑一条。否则先向 ``up``（较新）逐页
    滚动查找，命中、``top_reached``、无进展（``viewport_id`` 重复或 ``changed``
    为假）或预算耗尽即止；再向 ``down``（较旧）做同样查找，到 ``bottom_reached``、
    无进展或预算耗尽即止。全程只读，零点击/长按/输入；未命中返回 ``not_found``。
    预算不足时返回 ``not_found`` 且 ``budget_exhausted=True``，不越界派发动作。
    """

    if not isinstance(ref, ConversationRef):
        raise ValueError("ref must be a ConversationRef")
    try:
        listing = _read_list_snapshot(
            actions, deadline, operation_id,
            filter_source=getattr(actions, "_conversation_filter_source", None),
        )
    except BossActionError as error:
        if error.reason == "unsupported_page":
            return ConversationLocation("unsupported_page", error.page, None)
        if error.reason == "timeout":
            return ConversationLocation(
                "not_found", error.page, None, budget_exhausted=True,
            )
        raise

    match = _match_location(listing, ref)
    if match is not None:
        return match

    scans = 0
    for direction, boundary in (("up", "top_reached"), ("down", "bottom_reached")):
        seen: set[str] = set()
        while True:
            if getattr(listing, boundary):
                break
            if listing.viewport_id:
                if listing.viewport_id in seen:
                    break
                seen.add(listing.viewport_id)
            if time.monotonic() >= deadline:
                return ConversationLocation(
                    "not_found", listing.page, None, scans=scans, budget_exhausted=True,
                )
            try:
                listing = scroll_conversations(
                    actions, direction, deadline=deadline,
                    operation_id=operation_id, before=listing,
                )
            except BossActionError as error:
                if error.reason == "timeout":
                    return ConversationLocation(
                        "not_found", listing.page, None, scans=scans, budget_exhausted=True,
                    )
                raise
            scans += 1
            match = _match_location(listing, ref)
            if match is not None:
                return replace(match, scans=scans)
            if listing.changed is False:
                break
    return ConversationLocation("not_found", listing.page, None, scans=scans)
