"""消息清理测试共享的合成设备动作与列表页/证据构造辅助。"""

from types import SimpleNamespace
from actions.boss.messages import ConversationKind, ConversationRef, ConversationSummary, conversation_identity


class _FakeCleanupActions:
    """合成清理设备动作：按显式读取/滚动队列返回列表页，记录筛选、滚动与删除顺序。"""

    def __init__(self, *, reads, scrolls=None, applied=None, filter_ok=True,
                 restore_ok=True, restore_page=None, restore_error=None,
                 delete_results=None,
                 original_active=False, clock=None, on_delete=None,
                 on_scroll=None, scroll_error=None):
        """保存显式读取/滚动队列、筛选清除结果页与删除结果队列。"""

        self._reads = list(reads)
        self._scrolls = list(scrolls or [])
        self._applied = applied
        self._filter_ok = filter_ok
        self._restore_ok = restore_ok
        self._restore_page = restore_page
        self._restore_error = restore_error
        self._delete_results = list(delete_results or [])
        self._deleted_keys = set()
        self._clock = clock
        self._on_delete = on_delete
        self._on_scroll = on_scroll
        self._scroll_error = scroll_error
        self.original_active = original_active
        self.delete_calls = []
        self.delete_before = []
        self.filter_calls = []
        self.restore_calls = []
        self.scroll_calls = []
        self.swipe_counts = []
        self.swipe_fractions = []
        self.call_order = []
        self.device = SimpleNamespace(trace=SimpleNamespace(trace_id="synthetic-trace"))

    def open_messages(self, *, timeout_s):
        """返回合成消息列表页面状态。"""

        from actions.boss.types import PageKind, PageState

        self.call_order.append("open_messages")
        return PageState(kind=PageKind.MESSAGES, package="com.hpbr.bosszhipin")

    def read_conversation_list(self, *, timeout_s):
        """按队列弹出下一页；队列耗尽后重复最后一页并剔除已删除会话。"""

        self.call_order.append("read_conversation_list")
        if not self._reads:
            raise AssertionError("unexpected read_conversation_list")
        page = self._reads.pop(0) if len(self._reads) > 1 else self._reads[0]
        return _without_deleted(page, self._deleted_keys)

    def set_conversation_filter(self, mode, *, timeout_s):
        """模拟应用已读筛选；filter_ok=False 时返回未确认结果。"""

        self.filter_calls.append(mode)
        self.call_order.append("set_conversation_filter")
        if not self._filter_ok:
            return _list([], active=False, source="filter_state_unknown")
        return self._applied if self._applied is not None else _list(
            [], active=True, source="read",
        )

    def scroll_conversations(self, direction, *, timeout_s, before=None, swipe_count=1,
                             swipe_fraction=None):
        """按滚动队列返回新视口；队列耗尽后重复最后一页并剔除已删除会话。"""

        self.scroll_calls.append(direction)
        self.swipe_counts.append(swipe_count)
        self.swipe_fractions.append(swipe_fraction)
        self.call_order.append(f"scroll_{direction}")
        if self._on_scroll is not None:
            self._on_scroll(direction)
        if self._scroll_error is not None:
            raise self._scroll_error
        if not self._scrolls:
            raise AssertionError(f"unexpected scroll_conversations({direction})")
        page = self._scrolls.pop(0) if len(self._scrolls) > 1 else self._scrolls[0]
        return _without_deleted(page, self._deleted_keys)

    def restore_conversation_filter(self, *, original_active, timeout_s):
        """模拟清除已有筛选；restore_ok=False 时仍返回已激活筛选列表。"""

        self.restore_calls.append(original_active)
        self.call_order.append("restore_conversation_filter")
        if self._restore_error is not None:
            raise self._restore_error
        if not self._restore_ok:
            return _list([], active=True, source="read")
        if self._restore_page is not None:
            return self._restore_page
        return _list([], active=False, source="unfiltered")

    def delete_conversation(self, ref, *, timeout_s, before=None):
        """返回队列中的删除结果并记录传入的当前视口；仅 deleted 才从后续读中剔除目标。"""

        self.delete_calls.append(ref)
        self.delete_before.append(before)
        self.call_order.append("delete_conversation")
        if self._delete_results:
            result = self._delete_results.pop(0)
        else:
            result = _deleted_result(ref)
        if result.status == "deleted":
            self._deleted_keys.add(_ref_key(ref))
        if self._clock is not None:
            self._clock["t"] += 100.0
        if self._on_delete is not None:
            self._on_delete(ref)
        return result


def _ref_key(ref):
    """由引用生成比较用身份键。"""

    return conversation_identity(ref)


def _without_deleted(page, deleted_keys):
    """复制列表页并剔除已删除会话。"""

    if not deleted_keys:
        return page
    from dataclasses import replace

    remaining = tuple(
        item for item in page.items if _ref_key(item.ref) not in deleted_keys
    )
    return replace(page, items=remaining)


def _list(items, *, active, source, top=True, bottom=True, changed=True,
          overlap=False):
    """构造一个可指定顶部/底部/位移和重叠证据的合成列表页。"""

    from actions.boss.types import ListPage, PageKind, PageState

    return ListPage(
        items=tuple(items),
        changed=changed,
        top_reached=True if top else None,
        bottom_reached=True if bottom else None,
        filter_active=active,
        filter_source=source,
        overlap_refs=("synthetic-anchor",) if overlap else (),
        page=PageState(
            kind=PageKind.MESSAGES, package="com.hpbr.bosszhipin",
            activity=".MainActivity",
        ),
        ui_xml="<hierarchy/>",
    )


def _deleted_result(ref):
    """构造成功的 BOSS 删除结果。"""

    from actions.boss.types import DeleteConversationResult, PageKind, PageState

    page = PageState(kind=PageKind.MESSAGES, package="com.hpbr.bosszhipin")
    return DeleteConversationResult(
        status="deleted", reason=None, target_key="0123456789abcdef",
        page_before=page, page_after=page, before=None, menu=None,
        confirmation=None, after=None, confirm_clicks=1,
        effect_may_have_occurred=False,
    )


def _deleted_result_with_after(ref, after_xml: str):
    """构造带删除后紧邻视口证据的成功删除结果，用于验证复用 after 不再重读。"""

    from actions.boss.types import (
        DeleteConversationResult,
        PageKind,
        PageState,
        RecoveryEvidence,
    )

    page = PageState(
        kind=PageKind.MESSAGES, package="com.hpbr.bosszhipin", activity=".MainActivity",
    )
    after = RecoveryEvidence(
        page=page, ui_xml=after_xml, screenshot=None, candidates=(),
    )
    return DeleteConversationResult(
        status="deleted", reason=None, target_key="0123456789abcdef",
        page_before=page, page_after=page, before=after, menu=after,
        confirmation=after, after=after, confirm_clicks=1,
        effect_may_have_occurred=False,
    )


def _conversation_list_xml(*ids: str) -> str:
    """构造一份可解析的合成会话列表 XML：超期 HR 行、已未筛选、带顶部与底部标记。"""

    rows = "".join(
        '<node class="android.view.ViewGroup" resource-id="conversation_row" '
        f'clickable="true" bounds="[0,{370 + index * 200}][1080,{555 + index * 200}]" '
        '>'
        f'<node resource-id="tv_name" text="{contact}" bounds="[228,394][500,453]"/>'
        '<node resource-id="company" text="Synthetic Company"/>'
        '<node resource-id="job" text="Synthetic Job"/>'
        '<node resource-id="tv_msg" text="Synthetic preview"/>'
        '<node resource-id="tv_time_v2" text="2026/11/01"/></node>'
        for index, contact in enumerate(ids)
    )
    return (
        '<hierarchy bounds="[0,0][1080,2400]">'
        '<node text="顶部"/>'
        '<node resource-id="tv_filter" text="筛选" clickable="true" bounds="[859,383][1025,457]"/>'
        '<node class="androidx.recyclerview.widget.RecyclerView" resource-id="recyclerView" '
        'scrollable="true" bounds="[0,370][1080,2218]">' + rows + '</node>'
        '<node resource-id="tv_foot" text="以上是30天内的联系人"/>'
        '</hierarchy>'
    )


def _status_result(status, reason):
    """构造指定状态的 BOSS 删除结果。"""

    from actions.boss.types import DeleteConversationResult, PageKind, PageState

    page = PageState(kind=PageKind.MESSAGES, package="com.hpbr.bosszhipin")
    return DeleteConversationResult(
        status=status, reason=reason, target_key="0123456789abcdef",
        page_before=page, page_after=page, before=None, menu=None,
        confirmation=None, after=None,
        confirm_clicks=0 if status == "not_performed" else 1,
        effect_may_have_occurred=status == "unknown",
    )


def _result_with_evidence(ref):
    """构造一个带四阶段配对证据、状态为 deleted 的删除结果。"""

    from actions.boss.types import (
        DeleteConversationResult,
        PageKind,
        PageState,
        RecoveryEvidence,
    )

    page = PageState(kind=PageKind.MESSAGES, package="com.hpbr.bosszhipin")
    evidence = RecoveryEvidence(
        page=page, ui_xml="<hierarchy/>", screenshot=b"PNG", candidates=(),
    )
    return DeleteConversationResult(
        status="deleted", reason=None, target_key="0123456789abcdef",
        page_before=page, page_after=page, before=evidence, menu=evidence,
        confirmation=evidence, after=evidence, confirm_clicks=1,
        effect_may_have_occurred=False,
    )


def _old_summary(contact, *, unread=False, timestamp="2026/11/01",
                 kind=ConversationKind.HR):
    """构造一个合成会话（默认 HR、超期）。"""

    return ConversationSummary(
        ref=ConversationRef(
            contact=contact,
            company="Synthetic Company", job="Synthetic Job",
        ),
        preview="Synthetic preview must stay private",
        timestamp_text=timestamp,
        timestamp=timestamp,
        unread=unread,
        kind=kind,
        bounds=(0, 0, 100, 100),
    )
