"""验证 B3 会话读取动作的离线 XML 解析、导航和边界语义。"""

from __future__ import annotations

import html
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from actions.boss import (
    BossActionError,
    BossActions,
    ConversationRef,
    ConversationStartResult,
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


def _send_chat_xml(
    *, input_text: str = "", outbound: tuple[str, ...] = (), contact: str = "张三",
    message_ids: tuple[str, ...] | None = None,
) -> str:
    """构造有可核验会话、职位、单一编辑框和发送控件的聊天页。"""

    ids = message_ids or tuple(f"message-{index}" for index in range(len(outbound)))
    messages_xml = "".join(
        f'<node resource-id="message_item" data-id="{html.escape(ids[index], quote=True)}" direction="outbound" type="text">'
        f'<node text="{html.escape(text, quote=True)}"/></node>'
        for index, text in enumerate(outbound)
    )
    return (
        '<hierarchy><node text="聊天"/>'
        f'<node resource-id="chat_header_contact" conversation-id="c-1" text="{html.escape(contact, quote=True)}"/>'
        '<node resource-id="chat_header_company" text="示例公司"/>'
        '<node resource-id="chat_position" text="后端工程师"/>'
        f'<node resource-id="chat_input" class="android.widget.EditText" text="{html.escape(input_text, quote=True)}" bounds="[0,2000][900,2150]"/>'
        '<node resource-id="btn_send" clickable="true" text="发送" bounds="[900,2000][1080,2150]"/>'
        f'{messages_xml}</hierarchy>'
    )


def _job_detail_xml(*, action: str = "立即沟通") -> str:
    """构造身份完整并带唯一沟通按钮的职位详情。"""

    return (
        '<hierarchy><node text="职位描述"/><node resource-id="rv_list" bounds="[0,100][1080,2200]">'
        '<node resource-id="tv_job_name" text="后端工程师"/>'
        '<node resource-id="tv_com_name" text="示例公司"/>'
        '<node resource-id="tv_boss_name" text="张三"/>'
        f'<node resource-id="btn_chat" clickable="true" text="{action}" bounds="[400,1900][700,2050]"/>'
        '</node></hierarchy>'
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
        self.restore_error: DeviceError | None = None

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

    def prepare_text_input(
        self, keyboard_package: str, *, timeout_s: float, parent_operation_id: str | None = None,
    ) -> object:
        """记录临时输入法准备并返回可恢复的合成会话。"""

        self.calls.append(("prepare_text_input", keyboard_package, parent_operation_id))
        return "test-input-method-session"

    def restore_text_input(
        self, session: object, *, timeout_s: float, parent_operation_id: str | None = None,
    ) -> None:
        """记录恢复；可注入恢复失败而不接触设备。"""

        self.calls.append(("restore_text_input", session, parent_operation_id))
        if self.restore_error is not None:
            raise self.restore_error

    def input_text(
        self, text: str, *, method: str, keyboard_package: str, timeout_s: float,
        parent_operation_id: str | None = None,
    ) -> None:
        """记录提交给假设备的精确文本，不将其转成按键或发送动作。"""

        self.calls.append(("input_text", text, method, keyboard_package, parent_operation_id))


def _actions(device: _FakeDevice):
    """创建使用独立日志目录的 BOSS actions 对象。"""

    from actions.boss.actions import BossActions

    return BossActions(device)


class BossMessagesTests(unittest.TestCase):
    """覆盖 B2 沟通发送与 B3 会话读取的事实保留和动作边界。"""

    def test_start_conversation_verifies_job_and_distinguishes_existing_session(self) -> None:
        """核对详情和聊天身份，并把继续沟通与平台前置消息单独记录。"""

        ref = JobRef(title="后端工程师", company="示例公司", recruiter="张三")
        chat = _send_chat_xml(outbound=("平台自动招呼",))
        chat = chat.replace('direction="outbound" type="text"', 'direction="system" type="text"', 1)
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-existing-conversation", log_dir=log_dir)
            device = _FakeDevice(trace, [_job_detail_xml(action="继续沟通"), chat])
            result = BossActions(device).start_conversation(ref, timeout_s=2.0)

        self.assertEqual(result.mode, "existing_conversation")
        self.assertEqual(result.ref.contact, "张三")
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)
        self.assertEqual(result.initial_messages[0].direction, messages.MessageDirection.SYSTEM)

    def test_start_conversation_requires_dialog_confirmation_and_chat_identity(self) -> None:
        """已沟通过职位经明确确认后仍须核对聊天联系人和职位公司。"""

        dialog = (
            '<hierarchy><node resource-id="dialog" text="已沟通过"/>'
            '<node resource-id="confirm_continue" clickable="true" text="继续沟通" '
            'bounds="[300,1000][800,1200]"/></hierarchy>'
        )
        ref = JobRef(title="后端工程师", company="示例公司", recruiter="张三")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-confirm", log_dir=log_dir)
            device = _FakeDevice(trace, [_job_detail_xml(action="继续沟通"), dialog, _send_chat_xml()])
            result = BossActions(device).start_conversation(ref, timeout_s=2.0)

        self.assertEqual(result.mode, "existing_conversation")
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-contact-mismatch", log_dir=log_dir)
            device = _FakeDevice(trace, [_job_detail_xml(), _send_chat_xml(contact="另一位联系人")])
            with self.assertRaises(BossActionError) as raised:
                BossActions(device).start_conversation(ref, timeout_s=2.0)
        self.assertEqual(raised.exception.reason, "identity_mismatch")
        self.assertTrue(raised.exception.effect_may_have_occurred)

    def test_send_text_verifies_exact_draft_and_new_outbound_delta_once(self) -> None:
        """保留同文历史消息，通过新增消息数量证明本轮只发送一次。"""

        greeting = "您好，我关注这个岗位。"
        chat_before = _send_chat_xml(outbound=(greeting,))
        chat_draft = _send_chat_xml(input_text=greeting, outbound=(greeting,))
        chat_after = _send_chat_xml(outbound=(greeting, greeting))
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-send-delta", log_dir=log_dir)
            device = _FakeDevice(trace, [chat_before, chat_draft, chat_after])
            result = BossActions(device).send_text(
                ConversationRef(contact="张三", company="示例公司", job="后端工程师"),
                greeting,
                keyboard_package="com.android.adbkeyboard",
                timeout_s=10.0,
            )

        self.assertEqual(result.status, "performed")
        self.assertEqual(result.new_outbound_messages, 1)
        self.assertEqual(result.input_method_prepare, "prepared")
        self.assertEqual(result.input_method_restore, "restored")
        self.assertEqual(
            [call[1] for call in device.calls if call[0] == "input_text"], [greeting],
        )
        taps = [call for call in device.calls if call[0] == "tap"]
        self.assertEqual(len(taps), 2)
        self.assertEqual(taps[-1][1:3], (990, 2075))

    def test_send_text_preserves_draft_and_does_not_send_on_identity_mismatch(self) -> None:
        """已有草稿原样保留，身份不符时不准备输入法、不点击或发送。"""

        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-draft", log_dir=log_dir)
            device = _FakeDevice(trace, [_send_chat_xml(input_text="用户已有草稿")])
            with self.assertRaises(BossActionError) as raised:
                BossActions(device).send_text(
                    ref, "新招呼", keyboard_package="com.android.adbkeyboard", timeout_s=1.0,
                )
        self.assertEqual(raised.exception.reason, "draft_present")
        self.assertFalse(any(call[0] in {"tap", "input_text", "prepare_text_input"} for call in device.calls))

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-send-identity", log_dir=log_dir)
            device = _FakeDevice(trace, [_send_chat_xml(contact="另一位联系人")])
            with self.assertRaises(BossActionError) as raised:
                BossActions(device).send_text(
                    ref, "新招呼", keyboard_package="com.android.adbkeyboard", timeout_s=1.0,
                )
        self.assertEqual(raised.exception.reason, "identity_mismatch")
        self.assertFalse(any(call[0] in {"tap", "input_text", "prepare_text_input"} for call in device.calls))

    def test_send_text_unknown_history_and_restore_failure_are_reported_separately(self) -> None:
        """历史同文不能证明本轮发送，恢复失败也不覆盖已核验发送结果。"""

        greeting = "你好"
        snapshots = [
            _send_chat_xml(outbound=(greeting,)),
            _send_chat_xml(input_text=greeting, outbound=(greeting,)),
            _send_chat_xml(outbound=(greeting,)),
        ]
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-send-unknown", log_dir=log_dir)
            device = _FakeDevice(trace, snapshots)
            result = BossActions(device).send_text(
                ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
            )
        self.assertEqual(result.status, "unknown")
        self.assertEqual(result.new_outbound_messages, 0)
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-restore-failed", log_dir=log_dir)
            device = _FakeDevice(trace, [
                _send_chat_xml(),
                _send_chat_xml(input_text=greeting),
                _send_chat_xml(outbound=(greeting,)),
            ])
            device.restore_error = DeviceError(operation="restore_text_input", reason="restore_failed")
            result = BossActions(device).send_text(
                ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
            )
        self.assertEqual(result.status, "performed")
        self.assertEqual(result.new_outbound_messages, 1)
        self.assertEqual(result.input_method_restore, "failed")

    def test_send_text_does_not_count_old_same_text_scrolled_before_baseline_tail(self) -> None:
        """键盘隐藏后滚入的旧同文即使方向正确，也因位于发送前尾锚点之前而未知。"""

        greeting = "旧招呼"
        anchor_before = _send_chat_xml(outbound=("发送前锚点",), message_ids=("anchor",))
        anchor_draft = _send_chat_xml(
            input_text=greeting, outbound=("发送前锚点",), message_ids=("anchor",),
        )
        older_same_text_after = _send_chat_xml(
            outbound=(greeting, "发送前锚点"), message_ids=("old-message", "anchor"),
        )
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-send-scrolled-history", log_dir=log_dir)
            device = _FakeDevice(trace, [anchor_before, anchor_draft, older_same_text_after])
            result = BossActions(device).send_text(
                ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=6.0,
            )

        self.assertEqual(result.status, "unknown")
        self.assertEqual(result.new_outbound_messages, 0)
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

    def test_send_text_does_not_reclassify_old_message_status_as_new(self) -> None:
        """同一稳定消息 ID 仅内容状态变化，不能成为本轮新增消息。"""

        greeting = "旧招呼"
        before = _send_chat_xml(outbound=(greeting,), message_ids=("old-id",)).replace(
            '<node text="旧招呼"/>', '<node text="旧招呼"/><node text="已读"/>',
        )
        draft = before.replace('text="" bounds=', 'text="旧招呼" bounds=')
        after = _send_chat_xml(outbound=(greeting,), message_ids=("old-id",))
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-old-state-change", log_dir=log_dir)
            device = _FakeDevice(trace, [before, draft, after])
            result = BossActions(device).send_text(
                ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=6.0,
            )
        self.assertEqual(result.status, "unknown")
        self.assertEqual(result.new_outbound_messages, 0)
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

    def test_send_text_does_not_dispatch_restore_after_absolute_deadline(self) -> None:
        """设备超期返回时，不再用最小正超时突破调用方总截止时间。"""

        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        clock = {"now": 100.0}
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-absolute-deadline", log_dir=log_dir)
            device = _FakeDevice(trace, [_send_chat_xml()])
            original_prepare = device.prepare_text_input

            def overdue_prepare(*args, **kwargs):
                """模拟已派发设备准备在总截止时间后才返回。"""

                session = original_prepare(*args, **kwargs)
                clock["now"] = 111.0
                return session

            device.prepare_text_input = overdue_prepare
            with patch("actions.boss.messages.time.monotonic", side_effect=lambda: clock["now"]):
                result = messages.send_text(
                    BossActions(device), ref, "您好", keyboard_package="com.android.adbkeyboard",
                    deadline=110.0, operation_id="offline-deadline",
                )
        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.input_method_restore, "not_attempted_deadline")
        self.assertNotIn("restore_text_input", [call[0] for call in device.calls])
        self.assertNotIn("tap", [call[0] for call in device.calls])

    def test_start_conversation_accepts_real_new_job_confirmation_phrase(self) -> None:
        """按真实新职位提示文案选择唯一“沟通新职位”控件并区分新沟通。"""

        dialog = (
            '<hierarchy><node resource-id="dialog" text="温馨提示：是否就新职位继续沟通？"/>'
            '<node resource-id="dialog_actions" clickable="true" bounds="[100,900][980,1400]">'
            '<node resource-id="confirm_new_job" clickable="true" text="沟通新职位" '
            'bounds="[450,1100][850,1300]"/></node></hierarchy>'
        )
        ref = JobRef(title="后端工程师", company="示例公司", recruiter="张三")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-new-job-confirm", log_dir=log_dir)
            device = _FakeDevice(trace, [
                _job_detail_xml(action="继续沟通"), dialog, _send_chat_xml(),
            ])
            result = BossActions(device).start_conversation(ref, timeout_s=10.0)

        self.assertEqual(result.mode, "new_job_contact")
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

    def test_send_text_rejects_failure_marker_and_insufficient_restore_budget(self) -> None:
        """发送失败状态不算已发送，且没有恢复预留时不准备或点击发送。"""

        greeting = "您好，我关注这个岗位。"
        failed = _send_chat_xml(outbound=(greeting, greeting)).replace(
            '<node text="您好，我关注这个岗位。"/>',
            '<node text="您好，我关注这个岗位。"/><node resource-id="message_status" text="发送失败"/>',
        )
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-send-failure", log_dir=log_dir)
            device = _FakeDevice(trace, [
                _send_chat_xml(), _send_chat_xml(input_text=greeting), failed,
            ])
            result = BossActions(device).send_text(
                ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
            )
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.reason, "send_failed")
        self.assertEqual(result.new_outbound_messages, 0)

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-send-reserve", log_dir=log_dir)
            device = _FakeDevice(trace, [_send_chat_xml()])
            result = BossActions(device).send_text(
                ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=3.0,
            )
        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.reason, "send_restore_budget_unavailable")
        self.assertNotIn("prepare_text_input", [call[0] for call in device.calls])

    def test_send_text_keeps_pending_delivery_unknown(self) -> None:
        """新增我方气泡仍标为发送中时到期返回 unknown，而非 performed。"""

        greeting = "您好，我关注这个岗位。"
        sending = _send_chat_xml(outbound=("旧消息", greeting)).replace(
            '<node text="您好，我关注这个岗位。"/>',
            '<node text="您好，我关注这个岗位。"/><node resource-id="message_status" text="发送中"/>',
        )
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-send-pending", log_dir=log_dir)
            device = _FakeDevice(trace, [
                _send_chat_xml(), _send_chat_xml(input_text=greeting), sending,
            ])
            result = BossActions(device).send_text(
                ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=6.0,
            )

        self.assertEqual(result.status, "unknown")
        self.assertEqual(result.reason, "send_pending_unconfirmed")
        self.assertEqual(result.new_outbound_messages, 0)

    def test_list_keeps_system_row_and_unknown_unread(self) -> None:
        """系统通知独立分类，缺少角标的行不因筛选模式变成已读或未读。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-list", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml(selected="未读")])
            result = messages.read_conversation_list(_actions(device), deadline=1e12, operation_id="op-1")

        self.assertEqual(result.filter_mode, messages.ConversationFilterMode.UNREAD)
        self.assertEqual(len(result.items), 2)
        self.assertEqual(result.items[0].unread, True)
        self.assertEqual(result.items[0].unread_evidence, "visible_badge_count")
        self.assertIn("explicit_contact_field", result.items[0].kind_evidence)
        self.assertIn("explicit_stable_id", result.items[0].row_evidence)
        self.assertIn("visible_bounds", result.items[0].row_evidence)
        self.assertEqual(result.items[1].kind, messages.ConversationKind.SYSTEM)
        self.assertIsNone(result.items[1].unread)
        self.assertEqual(result.items[1].unread_evidence, "no_visible_unread_marker")
        self.assertIn("visible_system_marker", result.items[1].kind_evidence)

    def test_conversation_unread_evidence_preserves_yes_no_unknown(self) -> None:
        """只按明确 XML 角标判断未读或已读，缺少可见标记时保持 unknown。"""

        no_badge = _messages_xml().replace(
            '<node resource-id="unread_badge" text="2"/></node>', '</node>', 1
        )
        cases = (
            (_messages_xml(), True, "visible_badge_count"),
            (_messages_xml().replace('text="2"', 'text="0"', 1), False, "visible_badge_count"),
            (_messages_xml().replace(
                'resource-id="conversation_row" clickable="true"',
                'resource-id="conversation_row" unread="true" clickable="true"', 1
            ), True, "row_attribute:unread+visible_badge_count"),
            (no_badge.replace(
                'resource-id="conversation_row" clickable="true"',
                'resource-id="conversation_row" unread="false" clickable="true"', 1
            ), False, "row_attribute:unread"),
            (_messages_xml().replace(
                'resource-id="conversation_row" clickable="true"',
                'resource-id="conversation_row" unread="false" clickable="true"', 1
            ), None, "conflicting_unread_markers"),
            (no_badge, None, "no_visible_unread_marker"),
        )
        with tempfile.TemporaryDirectory() as log_dir:
            for index, (xml, expected_unread, expected_evidence) in enumerate(cases):
                with self.subTest(index=index):
                    trace = TraceContext.create(f"b3-unread-state-{index}", log_dir=log_dir)
                    result = BossActions(_FakeDevice(trace, [xml])).read_conversation_list(timeout_s=2.0)
                    self.assertEqual(result.items[0].unread, expected_unread)
                    self.assertEqual(result.items[0].unread_evidence, expected_evidence)

    def test_conversation_scroll_progress_never_infers_full_list_completion(self) -> None:
        """滚动无变化不算进展，局部视口也只有显式边界标签能证明到底。"""

        changed = _messages_xml().replace('text="张三"', 'text="李四"', 1)
        bottom = _messages_xml().replace(
            '</node></hierarchy>', '<node text="没有更多"/></node></hierarchy>', 1
        )
        cases = (
            (
                [_messages_xml(), _messages_xml().replace(
                    'bounds="[0,100][1000,300]"', 'bounds="[0,70][1000,270]"', 1
                )],
                False,
                None,
                "scroll_no_content_change",
            ),
            ([_messages_xml(), changed], True, None, "scroll_content_changed"),
            ([_messages_xml(), bottom], False, True, "scroll_no_content_change"),
        )
        with tempfile.TemporaryDirectory() as log_dir:
            for index, (snapshots, expected_changed, expected_bottom, evidence) in enumerate(cases):
                with self.subTest(index=index):
                    trace = TraceContext.create(f"b3-list-scroll-{index}", log_dir=log_dir)
                    result = BossActions(_FakeDevice(trace, snapshots)).scroll_conversations("down", timeout_s=2.0)
                    self.assertEqual(result.changed, expected_changed)
                    self.assertEqual(result.bottom_reached, expected_bottom)
                    self.assertIn(evidence, result.status_evidence)
                    if index == 1:
                        self.assertIn(
                            result.items[1].ref,
                            result.overlap_refs,
                        )
                    if expected_bottom is None:
                        self.assertNotIn("list_complete", result.status_evidence)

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
                def invoke(owner, *args, deadline, operation_id, expected_ref=None, _name=name):
                    """记录薄 facade 传递的绑定对象、总截止时间和操作 ID。"""

                    self.assertIs(owner, actions)
                    self.assertIsNone(expected_ref)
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
