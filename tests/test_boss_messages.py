"""验证 B3 会话读取动作的离线 XML 解析、导航和边界语义。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from actions.boss import (
    BossActionError,
    BossActions,
    ConversationRef,
    JobRef,
    ListPage,
    PageKind,
    PageState,
    jobs,
    messages,
)
from device.interface import DeviceError, DeviceKey, ForegroundApp, ScreenSize
from device.trace import TraceContext


def _messages_xml(*, selected: str = "全部", duplicate: bool = False, hidden_badge: bool = False) -> str:
    """构造含筛选、系统通知和 HR 行的合成消息列表。"""

    rows = (
        '<node resource-id="conversation_row" clickable="true" bounds="[0,100][1000,300]" conversation-id="c-1">'
        '<node resource-id="contact_name" text="张三"/><node text="你好，最近怎么样"/><node text="10:20"/>'
        '<node resource-id="unread_badge" text="2"' + (' visible-to-user="false"' if hidden_badge else '') + '/></node>'
        '<node resource-id="conversation_row" conversation-id="system-1" clickable="true" bounds="[0,320][1000,520]">'
        '<node text="发布了新职位"/><node text="昨天"/></node>'
    )
    if duplicate:
        rows += '<node resource-id="conversation_row" clickable="true" bounds="[0,540][1000,740]"><node resource-id="contact_name" text="张三"/></node>'
    labels = {
        "全部": '<node text="全部" clickable="true" selected="true" bounds="[0,0][100,80]"/>',
        "未读": '<node text="未读" clickable="true" selected="true" bounds="[100,0][200,80]"/>',
        "已读": '<node text="已读" clickable="true" selected="true" bounds="[200,0][300,80]"/>',
    }
    filters = "".join(
        labels[label] if label == selected else labels[label].replace(' selected="true"', "")
        for label in ("全部", "未读", "已读")
    )
    return f'<hierarchy><node resource-id="conversation_list" scrollable="true">{filters}{rows}</node></hierarchy>'


def _chat_xml(*, older: bool = False, conversation_id: str = "c-1", include_header: bool = True) -> str:
    """构造含方向、类型和时间的合成聊天视口。"""

    if older:
        body = (
            '<node resource-id="message_item" direction="inbound" bounds="[0,100][900,260]">'
            '<node text="较早的问题"/><node text="昨天"/></node>'
            '<node resource-id="message_item" direction="inbound" bounds="[0,280][900,440]">'
            '<node text="你好"/><node text="10:00"/></node>'
        )
    else:
        body = (
            '<node resource-id="message_item" direction="inbound" bounds="[0,100][900,260]">'
            '<node text="你好"/><node text="10:00"/></node>'
            '<node resource-id="message_item" direction="outbound" type="card" bounds="[100,300][1000,520]">'
            '<node text="职位卡片"/></node>'
        )
    header = (
        f'<node resource-id="chat_header_contact" conversation-id="{conversation_id}" text="张三"/>'
        if include_header else ""
    )
    return (
        f'<hierarchy><node text="聊天"/>' + header +
        '<node resource-id="chat_input" class="android.widget.EditText"/>'
        '<node text="发送"/>' + body + "</hierarchy>"
    )


class _FakeDevice:
    """提供不触发 ADB 的页面快照和动作记录。"""

    def __init__(self, trace: TraceContext, snapshots: list[str]) -> None:
        """保存前台 BOSS 页面序列，并在动作后切换快照。"""

        self.trace = trace
        self.device_alias = "b3-test"
        self.snapshots = snapshots
        self.index = 0
        self.calls: list[tuple[object, ...]] = []
        self.dump_count = 0
        self.dump_error_at: int | None = None
        self.dump_error: DeviceError | None = None

    def _xml(self) -> str:
        """返回当前合成 XML。"""

        return self.snapshots[min(self.index, len(self.snapshots) - 1)]

    def get_foreground_app(self, *, timeout_s: float, parent_operation_id: str | None = None) -> ForegroundApp:
        """返回 BOSS 前台并记录父操作。"""

        self.calls.append(("foreground", parent_operation_id))
        return ForegroundApp("com.hpbr.bosszhipin", ".MainActivity")

    def dump_ui(self, *, timeout_s: float, parent_operation_id: str | None = None) -> str:
        """返回当前快照。"""

        self.calls.append(("dump_ui", parent_operation_id))
        self.dump_count += 1
        if self.dump_count == self.dump_error_at and self.dump_error is not None:
            raise self.dump_error
        return self._xml()

    def get_screen_size(self, *, timeout_s: float, parent_operation_id: str | None = None) -> ScreenSize:
        """返回合成屏幕尺寸。"""

        return ScreenSize(1080, 2400)

    def tap(self, x: int, y: int, *, timeout_s: float, parent_operation_id: str | None = None) -> None:
        """记录点击并进入下一快照。"""

        self.calls.append(("tap", x, y, parent_operation_id))
        self.index = min(self.index + 1, len(self.snapshots) - 1)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int, *, timeout_s: float, parent_operation_id: str | None = None) -> None:
        """记录滚动并进入下一快照。"""

        self.calls.append(("swipe", x1, y1, x2, y2, parent_operation_id))
        self.index = min(self.index + 1, len(self.snapshots) - 1)

    def press_key(self, key: DeviceKey, *, timeout_s: float, parent_operation_id: str | None = None) -> None:
        """提供未使用的基础按键接口。"""

        self.calls.append(("press_key", key, parent_operation_id))


def _actions(device: _FakeDevice):
    """创建使用独立日志目录的 BOSS actions 对象。"""

    from actions.boss.actions import BossActions

    return BossActions(device)


class BossMessagesTests(unittest.TestCase):
    """覆盖 B3 读取动作的事实保留和动作边界。"""

    def test_list_keeps_system_row_and_unknown_unread(self) -> None:
        """系统通知独立分类，缺少角标的行不因筛选模式变成已读或未读。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-list", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml(selected="未读")])
            result = messages.read_conversation_list(_actions(device), deadline=1e12, operation_id="op-1")

        self.assertEqual(result.filter_mode, messages.ConversationFilterMode.UNREAD)
        self.assertEqual(len(result.items), 2)
        self.assertEqual(result.items[0].unread, True)
        self.assertEqual(result.items[1].kind, messages.ConversationKind.SYSTEM)
        self.assertIsNone(result.items[1].unread)

    def test_duplicate_identity_is_ambiguous_without_collapsing_rows(self) -> None:
        """重复可见联系人保留两行并标记歧义，不能只按文本点击。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-duplicate", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml(duplicate=True)])
            result = messages.read_conversation_list(_actions(device), deadline=1e12, operation_id="op-2")

        self.assertEqual(len(result.items), 3)
        self.assertTrue(result.items[0].ref.identity_ambiguous)
        self.assertTrue(result.items[2].ref.identity_ambiguous)

    def test_filter_requires_observed_selected_state(self) -> None:
        """筛选点击后必须读取 selected 状态，未确认时报告副作用不确定。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-filter", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml(selected="全部"), _messages_xml(selected="未读")])
            result = messages.set_conversation_filter(
                _actions(device), "unread", deadline=1e12, operation_id="op-3"
            )

        self.assertEqual(result.filter_mode, messages.ConversationFilterMode.UNREAD)
        self.assertEqual(device.calls[0][0], "foreground")
        self.assertEqual(device.calls[-1][0], "dump_ui")

    def test_scroll_conversation_returns_overlap_evidence(self) -> None:
        """聊天滚动只返回视口，并保留可解释的重复消息证据。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-scroll", log_dir=log_dir)
            device = _FakeDevice(trace, [_chat_xml(older=True), _chat_xml()])
            result = messages.scroll_conversation(
                _actions(device), "down", deadline=1e12, operation_id="op-4"
            )

        self.assertEqual(result.read_scope, "current_viewport")
        self.assertFalse(result.latest_tail_visible is True)
        self.assertEqual(len(result.overlap_evidence), 1)
        self.assertEqual(len(result.overlap_evidence[0]), 64)
        swipe = next(call for call in device.calls if call[0] == "swipe")
        self.assertGreater(swipe[2], swipe[4])

    def test_read_conversation_reports_viewport_scope_without_full_history_claim(self) -> None:
        """直接读取聊天页时保留当前视口范围和消息顺序。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-read", log_dir=log_dir)
            device = _FakeDevice(trace, [_chat_xml()])
            result = messages.read_conversation(
                _actions(device), deadline=1e12, operation_id="op-8"
            )

        self.assertEqual(result.read_scope, "current_viewport")
        self.assertEqual([message.order for message in result.messages], [0, 1])
        self.assertIsNone(result.latest_tail_visible)

    def test_open_conversation_marks_possible_unread_consumption(self) -> None:
        """打开带未读角标的会话后明确记录角标可能消耗。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-open", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml(), _chat_xml()])
            listing = messages.read_conversation_list(_actions(device), deadline=1e12, operation_id="op-5")
            result = messages.open_conversation(
                _actions(device), listing.items[0].ref, deadline=1e12, operation_id="op-6"
            )

        self.assertEqual(result.unread_effect, "may_have_been_consumed")
        self.assertEqual(result.messages[0].direction, messages.MessageDirection.INBOUND)
        self.assertEqual(result.messages[1].type, messages.MessageType.CARD)

    def test_open_ambiguous_reference_does_not_tap(self) -> None:
        """身份歧义在派发点击前失败。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-ambiguous", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml(duplicate=True)])
            with self.assertRaises(BossActionError) as raised:
                messages.open_conversation(
                    _actions(device), "张三", deadline=1e12, operation_id="op-7"
                )

        self.assertEqual(raised.exception.reason, "target_ambiguous")
        self.assertNotIn("tap", [call[0] for call in device.calls])

    def test_shared_list_type_and_all_b1_b3_facade_methods(self) -> None:
        """所有职位与会话动作复用唯一 ListPage 并经统一 action trace 派发。"""

        self.assertIs(jobs.ListPage, messages.ListPage)
        self.assertIs(jobs.ListPage, ListPage)
        expected_page = PageState(PageKind.MESSAGES)
        result = ListPage((), page=expected_page)
        methods = (
            (jobs, "read_job_list", lambda actions: actions.read_job_list(timeout_s=2.0)),
            (jobs, "scroll_jobs", lambda actions: actions.scroll_jobs("down", timeout_s=2.0)),
            (jobs, "open_job", lambda actions: actions.open_job(JobRef(title="职位", company="公司"), timeout_s=2.0)),
            (jobs, "read_job_detail", lambda actions: actions.read_job_detail(timeout_s=2.0)),
            (messages, "set_conversation_filter", lambda actions: actions.set_conversation_filter("unread", timeout_s=2.0)),
            (messages, "read_conversation_list", lambda actions: actions.read_conversation_list(timeout_s=2.0)),
            (messages, "scroll_conversations", lambda actions: actions.scroll_conversations("down", timeout_s=2.0)),
            (messages, "open_conversation", lambda actions: actions.open_conversation(ConversationRef(stable_id="id-1"), timeout_s=2.0)),
            (messages, "read_conversation", lambda actions: actions.read_conversation(timeout_s=2.0)),
            (messages, "scroll_conversation", lambda actions: actions.scroll_conversation("down", timeout_s=2.0)),
        )
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b1-b3-facade", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml()])
            actions = BossActions(device)
            called: list[tuple[str, str]] = []
            patches = []
            for module, name, _ in methods:
                def invoke(owner, *args, deadline, operation_id, _name=name):
                    """记录薄 facade 传递的绑定对象、总截止时间和操作 ID。"""

                    self.assertIs(owner, actions)
                    self.assertGreater(deadline, 0)
                    called.append((_name, operation_id))
                    return result

                patches.append(patch.object(module, name, side_effect=invoke))
            for patcher in patches:
                patcher.start()
            try:
                for _, _, call in methods:
                    self.assertIs(call(actions), result)
            finally:
                for patcher in reversed(patches):
                    patcher.stop()
            records = [json.loads(line) for line in Path(trace.log_path).read_text(encoding="utf-8").splitlines()]

        self.assertEqual([operation_id for _, operation_id in called], [f"op-{i}" for i in range(1, 11)])
        self.assertEqual(
            [row["operation"] for row in records if row["event"] == "start"],
            [f"boss.{name}" for _, name, _ in methods],
        )
        self.assertEqual(
            [row["result_summary"]["page_kind"] for row in records if row["event"] == "end"],
            [PageKind.MESSAGES.value] * len(methods),
        )

    def test_message_body_does_not_infer_direction_or_media_type(self) -> None:
        """正文里的方向、系统和图片字样不覆盖结构证据，嵌套文本不复制消息。"""

        xml = (
            '<hierarchy><node text="聊天"/><node class="android.widget.EditText"/>'
            '<node text="发送"/><node resource-id="message_item">'
            '<node resource-id="message_text" class="android.widget.TextView" '
            'text="我方说 system 图片 latest bottom_visible 只是正文"/></node></hierarchy>'
        )
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-body-labels", log_dir=log_dir)
            view = BossActions(_FakeDevice(trace, [xml])).read_conversation(timeout_s=2.0)
            records = Path(trace.log_path).read_text(encoding="utf-8")

        self.assertEqual(len(view.messages), 1)
        self.assertEqual(view.messages[0].direction, messages.MessageDirection.UNKNOWN)
        self.assertEqual(view.messages[0].type, messages.MessageType.TEXT)
        self.assertEqual(len(view.context_ref or ""), 64)
        self.assertIsNone(view.latest_tail_visible)
        self.assertNotIn("我方说 system 图片 latest bottom_visible 只是正文", records)

    def test_filter_state_and_hidden_badge_keep_unknown_evidence(self) -> None:
        """checkable 不等于 selected，隐藏角标不能被当作未读或已读证据。"""

        checkable_xml = _messages_xml(hidden_badge=True).replace(
            ' selected="true"', ' checkable="true"'
        ).replace('text="全部"', 'text="全部" content-desc="unselected"')
        cases = (
            (checkable_xml, None, None),
            (_messages_xml(selected="未读", hidden_badge=True), messages.ConversationFilterMode.UNREAD, None),
        )
        with tempfile.TemporaryDirectory() as log_dir:
            for index, (xml, expected_filter, expected_unread) in enumerate(cases):
                with self.subTest(index=index):
                    trace = TraceContext.create(f"b3-unknown-evidence-{index}", log_dir=log_dir)
                    result = BossActions(_FakeDevice(trace, [xml])).read_conversation_list(timeout_s=2.0)
                    self.assertEqual(result.filter_mode, expected_filter)
                    self.assertEqual(result.items[0].unread, expected_unread)
                    self.assertNotEqual(result.items[0].preview, "2")

    def test_reference_identity_overrides_stale_locator_and_system_rows_are_not_opened(self) -> None:
        """会话重定位依赖身份字段，旧坐标不能改指他人，系统通知不按 HR 打开。"""

        cases = (
            (ConversationRef(contact="其他联系人", locator="bounds:0,100,1000,300"), "target_unavailable"),
            (ConversationRef(stable_id="system-1", locator="row:1"), "unsupported_target_kind"),
        )
        with tempfile.TemporaryDirectory() as log_dir:
            for index, (ref, expected_reason) in enumerate(cases):
                with self.subTest(index=index):
                    trace = TraceContext.create(f"b3-reference-{index}", log_dir=log_dir)
                    device = _FakeDevice(trace, [_messages_xml()])
                    with self.assertRaises(BossActionError) as raised:
                        BossActions(device).open_conversation(ref, timeout_s=2.0)
                    self.assertEqual(raised.exception.reason, expected_reason)
                    self.assertNotIn("tap", [call[0] for call in device.calls])

    def test_unclassified_conversation_row_remains_unknown(self) -> None:
        """只有通用可见文字、没有联系人或系统证据时不冒称 HR。"""

        xml = (
            '<hierarchy><node text="全部"/><node text="未读"/><node text="已读"/>'
            '<node resource-id="conversation_row" clickable="true" bounds="[0,100][1000,300]">'
            '<node text="未知通知"/><node text="有一条更新"/></node></hierarchy>'
        )
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-unclassified-row", log_dir=log_dir)
            result = BossActions(_FakeDevice(trace, [xml])).read_conversation_list(timeout_s=2.0)

        self.assertEqual(len(result.items), 1)
        self.assertEqual(result.items[0].kind, messages.ConversationKind.UNKNOWN)
        self.assertIsNone(result.items[0].ref.contact)

    def test_row_text_does_not_become_list_boundary_evidence(self) -> None:
        """会话预览里的“没有更多”不代表同时到达列表顶部或底部。"""

        xml = _messages_xml().replace('你好，最近怎么样', '没有更多')
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-row-boundary-text", log_dir=log_dir)
            result = BossActions(_FakeDevice(trace, [xml])).read_conversation_list(timeout_s=2.0)

        self.assertIsNone(result.top_evidence)
        self.assertIsNone(result.bottom_evidence)

    def test_open_conversation_checks_chat_header_identity(self) -> None:
        """页面切到聊天后仍核对显式会话 ID，缺失或不一致不伪称打开成功。"""

        cases = (
            (_chat_xml(conversation_id="another-id"), "identity_mismatch"),
            (_chat_xml(include_header=False), "identity_unavailable"),
        )
        with tempfile.TemporaryDirectory() as log_dir:
            for index, (chat, expected_reason) in enumerate(cases):
                with self.subTest(index=index):
                    trace = TraceContext.create(f"b3-chat-identity-{index}", log_dir=log_dir)
                    device = _FakeDevice(trace, [_messages_xml(), chat])
                    actions = BossActions(device)
                    ref = actions.read_conversation_list(timeout_s=2.0).items[0].ref
                    with self.assertRaises(BossActionError) as raised:
                        actions.open_conversation(ref, timeout_s=2.0)
                    self.assertEqual(raised.exception.reason, expected_reason)
                    self.assertTrue(raised.exception.effect_may_have_occurred)
                    self.assertEqual(
                        {call[-1] for call in device.calls if call[0] in {"foreground", "dump_ui", "tap"}},
                        {"op-1", "op-2"},
                    )

    def test_open_conversation_verifies_real_header_without_container_marker(self) -> None:
        """真机聊天页无 header 容器标记时，用联系人核对且不因别的职位卡误判。"""

        listing_xml = (
            '<hierarchy><node resource-id="com.hpbr.bosszhipin:id/recyclerView" scrollable="true">'
            '<node clickable="true" bounds="[0,100][1000,300]">'
            '<node resource-id="com.hpbr.bosszhipin:id/tv_name" text="张三"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/tv_position" text="合成职位"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/tv_msg" text="你好"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/tv_time_v2" text="10:20"/>'
            '<node text="招聘者"/></node></node></hierarchy>'
        )
        chat_xml = (
            '<hierarchy>'
            '<node class="android.widget.EditText" '
            'resource-id="com.hpbr.bosszhipin:id/editText_with_scrollbar"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/tv_title" text="张三"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/tv_sub_title" text="合成公司 · 招聘者"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/tv_position_name" text="另一个职位"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/tv_content_text" text="你好"/>'
            '</hierarchy>'
        )
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-real-header", log_dir=log_dir)
            device = _FakeDevice(trace, [listing_xml, chat_xml])
            actions = BossActions(device)
            ref = actions.read_conversation_list(timeout_s=2.0).items[0].ref
            view = actions.open_conversation(ref, timeout_s=2.0)

        self.assertEqual(view.read_scope, "current_viewport")

    def test_post_filter_and_scroll_read_failures_preserve_possible_effect(self) -> None:
        """筛选点击或列表滚动成功后若复读失败，错误保留可能已发生的效果。"""

        cases = (
            ("filter", [_messages_xml(), _messages_xml(selected="未读")]),
            ("scroll", [_messages_xml(), _messages_xml()]),
        )
        with tempfile.TemporaryDirectory() as log_dir:
            for index, (action, snapshots) in enumerate(cases):
                with self.subTest(action=action):
                    trace = TraceContext.create(f"b3-effect-{index}", log_dir=log_dir)
                    device = _FakeDevice(trace, snapshots)
                    device.dump_error_at = 2
                    device.dump_error = DeviceError(operation="dump_ui", reason="command_failed", operation_id="device-op")
                    actions = BossActions(device)
                    with self.assertRaises(BossActionError) as raised:
                        if action == "filter":
                            actions.set_conversation_filter("unread", timeout_s=2.0)
                        else:
                            actions.scroll_conversations("down", timeout_s=2.0)
                    self.assertTrue(raised.exception.effect_may_have_occurred)
                    self.assertEqual(raised.exception.device_operation_id, "device-op")


if __name__ == "__main__":
    unittest.main()
