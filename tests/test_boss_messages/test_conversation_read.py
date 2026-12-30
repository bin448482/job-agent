"""验证会话读取、聊天滚动与消息解析的证据语义。"""

from __future__ import annotations

import tempfile
import unittest

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from actions.boss import (
    BossActions,
    PageKind,
    PageState,
    messages,
)
from actions.device.interface import (
    DeviceError,
    ForegroundApp,
)
from actions.device.trace import TraceContext
from tests.support.factories import (
    ctx,
    device_context,
)
from tests.support.xml import (
    chat_message,
    chat_viewport,
    node,
)

from tests.test_boss_messages.helpers import (
    _messages_xml,
    _real_structure_list_xml,
    _chat_xml,
    _FakeDevice,
    _actions,
)


class BossMessagesConversationReadTests(unittest.TestCase):
    """覆盖聊天消息解析、read/scroll_conversation 视口证据与列表 before 复用。"""

    def test_scroll_conversation_returns_viewport_after_swipe(self) -> None:
        """聊天滚动返回滚动后的当前视口并保留默认单次手势与脱敏 trace。"""

        with device_context(_FakeDevice, [_chat_xml(older=True), _chat_xml()], name='b3-scroll') as (trace, device):
            result = messages.scroll_conversation(
                _actions(device), "down", deadline=1e12, operation_id="op-4"
            )
            records = Path(trace.log_path).read_text(encoding="utf-8")

        self.assertEqual(result.read_scope, "current_viewport")
        self.assertFalse(result.latest_tail_visible is True)
        swipe = next(call for call in device.calls if call[0] == "swipe")
        self.assertGreater(swipe[2], swipe[4])
        self.assertEqual(device.swipe_durations, [300])
        self.assertNotIn("较早的问题", records)
        self.assertNotIn("你好", records)
        self.assertNotIn("职位卡片", records)

    def test_read_conversation_reports_viewport_scope_without_full_history_claim(self) -> None:
        """直接读取聊天页时保留当前视口范围和消息顺序。"""

        with device_context(_FakeDevice, [_chat_xml()], name='b3-read') as (trace, device):
            result = messages.read_conversation(
                _actions(device), deadline=1e12, operation_id="op-8"
            )

        self.assertEqual(result.read_scope, "current_viewport")
        self.assertEqual([message.order for message in result.messages], [0, 1])
        self.assertIsNone(result.latest_tail_visible)

    def test_message_body_does_not_infer_direction_or_media_type(self) -> None:
        """正文里的方向、系统和图片字样不覆盖结构证据，嵌套文本不复制消息。"""

        xml = (
            '<hierarchy><node text="聊天"/><node class="android.widget.EditText"/>'
            '<node text="发送"/><node resource-id="message_item">'
            '<node resource-id="message_text" class="android.widget.TextView" '
            'text="我方说 system 图片 latest bottom_visible 只是正文"/></node></hierarchy>'
        )
        with ctx('b3-body-labels') as trace:
            view = BossActions(_FakeDevice(trace, [xml])).read_conversation(timeout_s=2.0)
            records = Path(trace.log_path).read_text(encoding="utf-8")

        self.assertEqual(len(view.messages), 1)
        self.assertEqual(view.messages[0].direction, messages.MessageDirection.UNKNOWN)
        self.assertEqual(view.messages[0].type, messages.MessageType.TEXT)
        self.assertEqual(len(view.context_ref or ""), 64)
        self.assertIsNone(view.latest_tail_visible)
        self.assertNotIn("我方说 system 图片 latest bottom_visible 只是正文", records)

    def test_card_container_with_text_body_is_card_not_human_text(self) -> None:
        """卡片容器内的 tv_content_text 仍归类为 CARD，人工文本气泡保持 TEXT。"""

        xml = (
            '<hierarchy><node text="聊天"/><node class="android.widget.EditText"/>'
            '<node text="发送"/>'
            '<node resource-id="message_item" direction="outbound">'
            '<node resource-id="ll_card_view">'
            '<node resource-id="tv_content_text" text="合成的顶部动作请求卡片"/>'
            '</node></node>'
            '<node resource-id="message_item" direction="outbound">'
            '<node resource-id="message_text" class="android.widget.TextView">'
            '<node resource-id="tv_content_text" text="合成的人工文本气泡"/>'
            '</node></node></hierarchy>'
        )
        with ctx('b3-card-text-body') as trace:
            view = BossActions(_FakeDevice(trace, [xml])).read_conversation(timeout_s=2.0)

        self.assertEqual(len(view.messages), 2)
        self.assertEqual(view.messages[0].type, messages.MessageType.CARD)
        self.assertEqual(view.messages[0].content, "合成的顶部动作请求卡片")
        self.assertEqual(view.messages[1].type, messages.MessageType.TEXT)
        self.assertEqual(view.messages[1].content, "合成的人工文本气泡")

    def test_scroll_conversation_gesture_is_bounded_to_message_viewport(self) -> None:
        """聊天滚动手势限制在消息流视口内，记录起止坐标与时长。"""

        xml = chat_viewport(
            chat_message(text="你好", direction="inbound", bounds="[0,200][900,400]")
            + chat_message(
                text="职位卡片", direction="outbound", message_type="card", card=True,
                bounds="[100,500][1000,700]",
            ),
            header=(
                node(text="聊天")
                + node(resource_id="chat_input", class_="android.widget.EditText")
                + node(text="发送")
            ),
            bounds="[0,100][1080,1990]",
            screen_bounds="[0,0][1080,2400]",
        )
        with device_context(
            _FakeDevice, [xml, xml], name="b3-chat-scroll-viewport-bounds",
        ) as (trace, device):
            result = messages.scroll_conversation(
                _actions(device), "down", deadline=1e12, operation_id="op-viewport",
            )

        self.assertEqual(result.read_scope, "current_viewport")
        self.assertEqual(device.swipes, [(540, 1517, 540, 572, 300)])
        _, y1, _, y2, duration_ms = device.swipes[0]
        self.assertGreaterEqual(y1, 100)
        self.assertLessEqual(y2, 1990)
        self.assertLess(y2, y1)
        self.assertEqual(duration_ms, 300)

    def test_recycler_parses_card_rows_and_consecutive_textless_context(self) -> None:
        """消息容器内大卡片/名片/PK 卡片与连续无文本节点均作为上下文解析。"""

        messages_xml = (
            node(
                node(text="合成职位详情", resource_id="tv_job_title")
                + node(text="合成公司", resource_id="tv_company_name"),
                resource_id="job_detail_card", bounds="[0,120][1080,1100]",
            )
            + node(
                node(text="合成联系人名片", resource_id="tv_card_content"),
                resource_id="contact_card_view", bounds="[40,1120][900,1820]",
            )
            + node(resource_id="ll_card_view", bounds="[40,1840][900,1900]")
            + node(resource_id="pk_card_view", bounds="[40,1920][900,1980]")
            + node(resource_id="message_card_view", bounds="[40,2000][900,2060]")
            + node(
                node(text="12-29 21:54", resource_id="tv_content_text"),
                resource_id="message_item", bounds="[40,2070][500,2110]",
            )
            + node(
                node(text="送达", resource_id="tv_status"),
                resource_id="message_item", direction="outbound",
                bounds="[40,2120][300,2160]",
            )
        )
        xml = chat_viewport(
            messages_xml, bounds="[0,100][1080,2200]",
            screen_bounds="[0,0][1080,2400]",
        )
        page = PageState(PageKind.CHAT, "com.hpbr.bosszhipin", ".ChatActivity")
        view = messages._view_from_xml(page, xml, ref=None)

        self.assertEqual(
            [message.type for message in view.messages],
            [
                messages.MessageType.CARD, messages.MessageType.CARD,
                messages.MessageType.CARD, messages.MessageType.CARD,
                messages.MessageType.CARD, messages.MessageType.TEXT,
            ],
        )
        self.assertEqual(
            [message.content for message in view.messages],
            [
                "合成职位详情\n合成公司", "合成联系人名片", None, None, None,
                "12-29 21:54",
            ],
        )
        self.assertEqual(
            [message.direction for message in view.messages],
            [
                messages.MessageDirection.UNKNOWN, messages.MessageDirection.UNKNOWN,
                messages.MessageDirection.UNKNOWN, messages.MessageDirection.UNKNOWN,
                messages.MessageDirection.UNKNOWN, messages.MessageDirection.SYSTEM,
            ],
        )

    def test_message_delivery_status_requires_explicit_delivered_or_read_marker(self) -> None:
        """送达/已读仅附着到对应出站文本，发送中/失败/无状态/未读不冒充已送达。"""

        def message_with_status(text: str, status: str | None):
            """构造气泡与同行状态子节点。"""

            body = node(text=text, resource_id="com.hpbr.bosszhipin:id/tv_content_text")
            if status is not None:
                body += node(text=status, resource_id="com.hpbr.bosszhipin:id/tv_status")
            return chat_message(direction="outbound", children=body)

        xml = chat_viewport(
            chat_message(text="合成问题", direction="inbound")
            + message_with_status("合成送达回复", "送达")
            + message_with_status("合成已读回复", "已读")
            + message_with_status("合成发送中回复", "发送中")
            + message_with_status("合成失败回复", "发送失败")
            + message_with_status("合成无状态回复", None)
            + message_with_status("合成未读回复", "未读")
            + message_with_status("合成的独立状态回复", None)
            + chat_message(
                children=node(text="送达", resource_id="com.hpbr.bosszhipin:id/tv_status"),
                direction="outbound",
            ),
        )
        page = PageState(PageKind.CHAT, "com.hpbr.bosszhipin", ".ChatActivity")
        view = messages._view_from_xml(page, xml, ref=None)
        outbound = [
            message for message in view.messages
            if message.direction == messages.MessageDirection.OUTBOUND
            and message.type == messages.MessageType.TEXT
        ]
        self.assertEqual(
            [(message.content, message.delivery_status) for message in outbound],
            [
                ("合成送达回复", "delivered"),
                ("合成已读回复", "delivered"),
                ("合成发送中回复", "pending"),
                ("合成失败回复", "failed"),
                ("合成无状态回复", None),
                ("合成未读回复", None),
                ("合成的独立状态回复", "delivered"),
            ],
        )
        self.assertFalse(any(message.content == "送达" for message in view.messages))

    def test_delivery_status_does_not_cross_inbound_or_card_rows(self) -> None:
        """独立状态行只附着到紧邻的最近出站文本，不跨入站/卡片或带状态卡片。"""

        def outbound(text: str):
            """构造无行内状态的出站文本气泡。"""

            return chat_message(
                children=node(
                    text=text,
                    resource_id="com.hpbr.bosszhipin:id/tv_content_text",
                ),
                direction="outbound",
            )

        def status_row(text: str):
            """构造无方向的独立状态元数据行。"""

            return chat_message(
                children=node(
                    text=text,
                    resource_id="com.hpbr.bosszhipin:id/tv_status",
                ),
                direction=None,
            )

        inbound_with_status = chat_message(
            children=(
                node(text="合成入站卡片", resource_id="com.hpbr.bosszhipin:id/tv_content_text")
                + node(text="已读", resource_id="com.hpbr.bosszhipin:id/tv_status")
            ),
            direction="inbound",
        )
        card_with_status = chat_message(
            children=(
                node(text="合成卡片", resource_id="com.hpbr.bosszhipin:id/tv_content_text")
                + node(text="送达", resource_id="com.hpbr.bosszhipin:id/tv_status")
            ),
            direction="outbound",
            message_type="card",
            card=True,
        )
        xml = chat_viewport(
            outbound("合成的首条出站")
            + chat_message(
                children=node(
                    text="合成的入站消息",
                    resource_id="com.hpbr.bosszhipin:id/tv_content_text",
                ),
                direction="inbound",
            )
            + status_row("已送达")
            + outbound("合成的第二条出站")
            + card_with_status
            + status_row("送达")
            + outbound("合成的第三条出站")
            + inbound_with_status
            + status_row("已读"),
        )
        page = PageState(PageKind.CHAT, "com.hpbr.bosszhipin", ".ChatActivity")
        view = messages._view_from_xml(page, xml, ref=None)
        self.assertEqual(
            [
                (message.content, message.direction, message.type, message.delivery_status)
                for message in view.messages
            ],
            [
                ("合成的首条出站", messages.MessageDirection.OUTBOUND,
                 messages.MessageType.TEXT, None),
                ("合成的入站消息", messages.MessageDirection.INBOUND,
                 messages.MessageType.TEXT, None),
                ("合成的第二条出站", messages.MessageDirection.OUTBOUND,
                 messages.MessageType.TEXT, None),
                ("合成卡片", messages.MessageDirection.OUTBOUND,
                 messages.MessageType.CARD, "delivered"),
                ("合成的第三条出站", messages.MessageDirection.OUTBOUND,
                 messages.MessageType.TEXT, None),
                ("合成入站卡片", messages.MessageDirection.INBOUND,
                 messages.MessageType.TEXT, "delivered"),
            ],
        )

    def test_read_conversation_list_include_screenshot_flag(self) -> None:
        """include_screenshot=False 不读截图、列表仍解析、未读视觉证据降级。"""

        with tempfile.TemporaryDirectory() as log_dir:
            skip_trace = TraceContext.create("b3-skip-screenshot", log_dir=log_dir)
            skip_device = _FakeDevice(skip_trace, [_real_structure_list_xml()])
            skipped = _actions(skip_device).read_conversation_list(
                timeout_s=2.0,
                include_screenshot=False,
            )
            default_trace = TraceContext.create("b3-default-screenshot", log_dir=log_dir)
            default_device = _FakeDevice(default_trace, [_real_structure_list_xml()])
            paired = _actions(default_device).read_conversation_list(
                timeout_s=2.0,
            )

        self.assertNotIn("screenshot", [call[0] for call in skip_device.calls])
        self.assertIsNone(skipped.screenshot)
        self.assertEqual(len(skipped.items), 1)
        self.assertEqual(skipped.items[0].ref.contact, "合成联系人")
        self.assertIsNone(skipped.items[0].unread)
        self.assertEqual(skipped.items[0].unread_evidence, "screenshot_skipped")
        self.assertIn("screenshot", [call[0] for call in default_device.calls])
        self.assertIsNotNone(paired.screenshot)
        self.assertEqual(paired.items[0].unread_evidence, "badge_subcontrol_unavailable")

    def test_read_conversation_list_before_reuses_xml_with_fresh_screenshot(self) -> None:
        """传入新鲜列表 XML 时复用该 XML，仍重新截图并核对前台一次。"""

        xml = _real_structure_list_xml()
        page = PageState(PageKind.MESSAGES, "com.hpbr.bosszhipin", ".MainActivity")
        with tempfile.TemporaryDirectory() as log_dir:
            for include in (True, False):
                with self.subTest(include_screenshot=include):
                    device = _FakeDevice(
                        TraceContext.create(f"b3-list-before-{include}", log_dir=log_dir),
                        [xml],
                    )
                    result = _actions(device).read_conversation_list(
                        timeout_s=2.0, include_screenshot=include,
                        before=(page, xml),
                    )
                    calls = [call[0] for call in device.calls]
                    self.assertEqual(device.dump_count, 0)
                    self.assertEqual(calls.count("foreground"), 1)
                    self.assertEqual(calls.count("screenshot"), 1 if include else 0)
                    self.assertEqual(result.items[0].ref.contact, "合成联系人")
                    self.assertEqual(result.screenshot is not None, include)
                    if include:
                        self.assertNotEqual(
                            result.items[0].unread_evidence, "screenshot_skipped")
                    else:
                        self.assertEqual(
                            result.items[0].unread_evidence, "screenshot_skipped")

    def test_read_conversation_list_before_falls_back_on_guard_failure(self) -> None:
        """复用守卫任一不满足（含前台、页面、XML、截图或配对）都回退完整读取。"""

        good_xml = _messages_xml()
        page = PageState(PageKind.MESSAGES, "com.hpbr.bosszhipin", ".MainActivity")
        cases = (
            ("missing", None),
            ("not_tuple", "x"),
            ("page_kind", (PageState(PageKind.CHAT), good_xml)),
            ("package", (PageState(PageKind.MESSAGES, "other", ".MainActivity"), good_xml)),
            ("empty_xml", (page, " ")),
            ("corrupt_xml", (page, "<hierarchy>")),
            ("activity", (replace(page, activity=".OldActivity"), good_xml)),
            ("xml_page", (page, _chat_xml())),
        )
        with tempfile.TemporaryDirectory() as log_dir:
            for name, before in cases:
                with self.subTest(case=name):
                    device = _FakeDevice(
                        TraceContext.create(f"b3-list-before-{name}", log_dir=log_dir),
                        [good_xml],
                    )
                    result = _actions(device).read_conversation_list(
                        timeout_s=2.0, before=before,
                    )
                    self.assertEqual(device.dump_count, 1)
                    self.assertEqual(result.items[0].ref.contact, "张三")
            device = _FakeDevice(
                TraceContext.create("b3-list-before-foreground", log_dir=log_dir),
                [good_xml],
            )
            actions = _actions(device)
            with patch.object(device, "get_foreground_app", side_effect=[
                ForegroundApp("synthetic.other", ".MainActivity"),
                ForegroundApp(actions.boss_package, ".MainActivity"),
            ]):
                result = actions.read_conversation_list(
                    timeout_s=2.0, before=(page, good_xml),
                )
            self.assertEqual(device.dump_count, 1)
            self.assertEqual(result.items[0].ref.contact, "张三")
            for name, configure in (
                ("screenshot_error",
                 lambda d: setattr(d, "screenshot_error", DeviceError(
                     operation="screenshot", reason="synthetic"))),
                ("screenshot_unpaired",
                 lambda d: setattr(d, "screenshot_bytes", b"not-a-png")),
            ):
                with self.subTest(case=name):
                    structure_xml = _real_structure_list_xml()
                    device = _FakeDevice(
                        TraceContext.create(f"b3-list-before-{name}", log_dir=log_dir),
                        [structure_xml],
                    )
                    configure(device)
                    result = _actions(device).read_conversation_list(
                        timeout_s=2.0, before=(page, structure_xml),
                    )
                    calls = [call[0] for call in device.calls]
                    self.assertEqual(device.dump_count, 1)
                    self.assertEqual(calls.count("screenshot"), 2)
                    self.assertEqual(result.items[0].ref.contact, "合成联系人")
                    self.assertIsNone(result.screenshot)
                    if name == "screenshot_error":
                        self.assertEqual(
                            result.items[0].unread_evidence, "screenshot_read_failed")
                    else:
                        self.assertEqual(
                            result.items[0].unread_evidence, "screenshot_invalid")


if __name__ == "__main__":
    unittest.main()
