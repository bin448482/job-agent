"""验证 B3 会话读取动作的离线 XML 解析、导航和边界语义。"""

from __future__ import annotations

import tempfile
import unittest

from boss import BossActionError
from boss import messages
from device.interface import DeviceKey, ForegroundApp, ScreenSize
from device.trace import TraceContext


def _messages_xml(*, selected: str = "全部", duplicate: bool = False) -> str:
    """构造含筛选、系统通知和 HR 行的合成消息列表。"""

    rows = (
        '<node resource-id="conversation_row" clickable="true" bounds="[0,100][1000,300]" conversation-id="c-1">'
        '<node text="张三"/><node text="你好，最近怎么样"/><node text="10:20"/>'
        '<node resource-id="unread_badge" text="2"/></node>'
        '<node resource-id="conversation_row" clickable="true" bounds="[0,320][1000,520]">'
        '<node text="发布了新职位"/><node text="昨天"/></node>'
    )
    if duplicate:
        rows += '<node resource-id="conversation_row" clickable="true" bounds="[0,540][1000,740]"><node text="张三"/></node>'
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


def _chat_xml(*, older: bool = False) -> str:
    """构造含方向、类型和时间的合成聊天视口。"""

    if older:
        body = (
            '<node resource-id="message_item" direction="inbound" bounds="[0,100][900,260]">'
            '<node text="较早的问题"/><node text="昨天"/></node>'
        )
    else:
        body = (
            '<node resource-id="message_item" direction="inbound" bounds="[0,100][900,260]">'
            '<node text="你好"/><node text="10:00"/></node>'
            '<node resource-id="message_item" direction="outbound" type="card" bounds="[100,300][1000,520]">'
            '<node text="职位卡片"/></node>'
        )
    return (
        '<hierarchy><node text="聊天"/><node resource-id="chat_input" class="android.widget.EditText"/>'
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

    from boss.actions import BossActions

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
            device = _FakeDevice(trace, [_chat_xml(), _chat_xml(older=True)])
            result = messages.scroll_conversation(
                _actions(device), "down", deadline=1e12, operation_id="op-4"
            )

        self.assertEqual(result.read_scope, "current_viewport")
        self.assertFalse(result.latest_tail_visible is True)
        self.assertEqual(result.overlap_evidence, ())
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


if __name__ == "__main__":
    unittest.main()
