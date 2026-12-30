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

    def test_scroll_conversation_returns_overlap_evidence(self) -> None:
        """聊天滚动只返回视口，并保留可解释的重复消息证据。"""

        with device_context(_FakeDevice, [_chat_xml(older=True), _chat_xml()], name='b3-scroll') as (trace, device):
            result = messages.scroll_conversation(
                _actions(device), "down", deadline=1e12, operation_id="op-4"
            )

        self.assertEqual(result.read_scope, "current_viewport")
        self.assertFalse(result.latest_tail_visible is True)
        self.assertEqual(len(result.overlap_evidence), 1)
        self.assertEqual(len(result.overlap_evidence[0]), 64)
        swipe = next(call for call in device.calls if call[0] == "swipe")
        self.assertGreater(swipe[2], swipe[4])
        self.assertEqual(device.swipe_durations, [300])

    def test_scroll_conversation_small_slow_swipe_and_trace_redaction(self) -> None:
        """聊天滚动可传小跨度与慢时长，默认仍 25%–75% 与 300ms，trace 仅记脱敏数值。"""

        cases = (
            ("default", {}, (540, 600, 540, 1800), 300),
            (
                "small_slow",
                {"swipe_fraction": 0.2, "swipe_duration_ms": 900},
                (540, 960, 540, 1440), 900,
            ),
        )
        with tempfile.TemporaryDirectory() as log_dir:
            for index, (name, kwargs, expected_swipe, expected_duration) in enumerate(cases):
                with self.subTest(case=name):
                    trace = TraceContext.create(f"b3-chat-scroll-{index}", log_dir=log_dir)
                    device = _FakeDevice(trace, [_chat_xml(older=True), _chat_xml()])
                    result = _actions(device).scroll_conversation(
                        "up", timeout_s=2.0, **kwargs,
                    )
                    swipe = next(call for call in device.calls if call[0] == "swipe")
                    self.assertEqual(swipe[1:5], expected_swipe)
                    self.assertEqual(device.swipe_durations, [expected_duration])
                    self.assertEqual(result.read_scope, "current_viewport")
                    log = Path(trace.log_path).read_text(encoding="utf-8")
                    self.assertNotIn("较早的问题", log)
                    self.assertNotIn("你好", log)
                    self.assertNotIn("职位卡片", log)
                    if kwargs:
                        self.assertIn("swipe_fraction", log)
                        self.assertIn("swipe_duration_ms", log)
                    else:
                        self.assertNotIn("swipe_fraction", log)
                        self.assertNotIn("swipe_duration_ms", log)

    def test_scroll_conversation_rejects_invalid_swipe_parameters_before_device(self) -> None:
        """聊天滚动非法 span/时长在读取与手势前 ValueError，零设备调用。"""

        invalid = (
            {"swipe_fraction": 0.05}, {"swipe_fraction": 0.51},
            {"swipe_fraction": True}, {"swipe_fraction": "0.2"},
            {"swipe_fraction": float("nan")},
            {"swipe_duration_ms": 99}, {"swipe_duration_ms": 2001},
            {"swipe_duration_ms": True}, {"swipe_duration_ms": 900.0},
            {"swipe_duration_ms": "900"},
        )
        with device_context(
            _FakeDevice, [_chat_xml()], name="b3-chat-scroll-invalid",
        ) as (trace, device):
            actions = _actions(device)
            for kwargs in invalid:
                with self.subTest(kwargs=kwargs):
                    with self.assertRaises(ValueError):
                        actions.scroll_conversation("up", timeout_s=2.0, **kwargs)
                    with self.assertRaises(ValueError):
                        messages.scroll_conversation(
                            actions, "up", deadline=1e12, operation_id="op-invalid",
                            **kwargs,
                        )
            self.assertEqual(device.calls, [])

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

    def test_view_parser_marks_only_boundary_clipped_rows_by_recycler_viewport(self) -> None:
        """RecyclerView 视口内仅首尾越界行标记边界裁切，中间完整行不受影响。"""

        xml = chat_viewport(
            chat_message(
                text="顶部裁切", direction="inbound", message_id="clip-top",
                bounds="[0,40][900,200]",
            )
            + chat_message(
                text="中间完整", direction="inbound", message_id="mid-1",
                bounds="[0,220][900,380]",
            )
            + chat_message(
                text="底部卡片", direction="outbound", message_type="card", card=True,
                message_id="clip-bottom", bounds="[100,1900][1000,2100]",
            ),
            bounds="[0,100][1080,2000]",
            screen_bounds="[0,0][1080,2400]",
        )
        page = PageState(PageKind.CHAT, "com.hpbr.bosszhipin", ".ChatActivity")
        view = messages._view_from_xml(page, xml, ref=None)

        self.assertEqual(
            [message.boundary_clipped for message in view.messages],
            [True, False, True],
        )
        self.assertEqual(
            [message.type for message in view.messages],
            [messages.MessageType.TEXT, messages.MessageType.TEXT, messages.MessageType.CARD],
        )
        self.assertEqual(
            [message.content for message in view.messages],
            ["顶部裁切", "中间完整", "底部卡片"],
        )
        self.assertEqual(view.missing_or_truncated, ())

        plain = messages._view_from_xml(page, _chat_xml(), ref=None)
        self.assertFalse(any(message.boundary_clipped for message in plain.messages))
        self.assertEqual(plain.missing_or_truncated, ())

    def test_view_parser_explains_clipped_unknown_boundary_and_flags_interior_clip(self) -> None:
        """无 Recycler 时以根视口识别裁切 UNKNOWN/卡片边界，内部裁切记几何不完整标记。"""

        fallback_xml = chat_viewport(
            chat_message(direction="inbound", bounds="[0,-40][200,180]")
            + chat_message(
                text="中间完整消息", direction="inbound", bounds="[0,220][900,400]",
            )
            + chat_message(
                text="底部卡片", direction="outbound", message_type="card", card=True,
                bounds="[100,1900][1000,2050]",
            ),
            resource_id=None,
            screen_bounds="[0,0][1080,2000]",
        )
        page = PageState(PageKind.CHAT, "com.hpbr.bosszhipin", ".ChatActivity")
        fallback = messages._view_from_xml(page, fallback_xml, ref=None)

        self.assertEqual(
            [message.boundary_clipped for message in fallback.messages],
            [True, False, True],
        )
        self.assertEqual(
            [message.type for message in fallback.messages],
            [messages.MessageType.UNKNOWN, messages.MessageType.TEXT, messages.MessageType.CARD],
        )
        self.assertEqual(
            [message.content for message in fallback.messages],
            [None, "中间完整消息", "底部卡片"],
        )
        self.assertEqual(fallback.missing_or_truncated, ("message_type_unresolved",))

        interior_xml = chat_viewport(
            chat_message(text="完整一", direction="inbound", bounds="[0,100][900,300]")
            + chat_message(text="内部裁切", direction="inbound", bounds="[0,400][900,2050]")
            + chat_message(text="完整二", direction="outbound", bounds="[0,1500][900,1700]"),
            resource_id=None,
            screen_bounds="[0,0][1080,2000]",
        )
        interior = messages._view_from_xml(page, interior_xml, ref=None)

        self.assertFalse(any(message.boundary_clipped for message in interior.messages))
        self.assertEqual(
            interior.missing_or_truncated, ("message_geometry_clipped",),
        )

    def test_view_parser_handles_boundary_fragments_repeated_ids_and_missing_bounds(self) -> None:
        """空卡片残片/未知方向上下文与重复 ID 不误判，缺 bounds 不猜测裁切或内部越界。"""

        page = PageState(PageKind.CHAT, "com.hpbr.bosszhipin", ".ChatActivity")
        cases = (
            (
                "empty_and_unknown_fragments",
                chat_viewport(
                    chat_message(
                        direction="inbound", message_type="card", card=True,
                        message_id="frag-top", bounds="[0,0][900,250]",
                    )
                    + chat_message(
                        text="中间完整", direction="inbound", message_id="mid",
                        bounds="[0,300][900,450]",
                    )
                    + chat_message(
                        direction="unknown", message_type="card", card=True,
                        message_id="frag-bottom", bounds="[100,1900][1000,2100]",
                    ),
                ),
                dict(
                    boundary_clipped=[True, False, True],
                    types=[messages.MessageType.CARD, messages.MessageType.TEXT,
                           messages.MessageType.CARD],
                    directions=[messages.MessageDirection.INBOUND,
                                messages.MessageDirection.INBOUND,
                                messages.MessageDirection.UNKNOWN],
                    contents=[None, "中间完整", None],
                    missing=(),
                ),
            ),
            (
                "interior_clip_and_missing_bounds",
                chat_viewport(
                    chat_message(text="完整一", direction="inbound", bounds="[0,100][900,300]")
                    + chat_message(
                        text="内部裁切", direction="inbound", bounds="[0,400][900,2050]",
                    )
                    + chat_message(text="缺边界", direction="inbound"),
                ),
                dict(
                    boundary_clipped=[False, False, False],
                    types=[messages.MessageType.TEXT] * 3,
                    directions=[messages.MessageDirection.INBOUND] * 3,
                    contents=["完整一", "内部裁切", "缺边界"],
                    missing=("message_geometry_clipped",),
                ),
            ),
            (
                "repeated_message_ids",
                chat_viewport(
                    chat_message(text="重复一", direction="inbound", message_id="dup")
                    + chat_message(text="重复二", direction="outbound", message_id="dup"),
                ),
                dict(
                    boundary_clipped=[False, False],
                    types=[messages.MessageType.TEXT] * 2,
                    directions=[messages.MessageDirection.INBOUND,
                                messages.MessageDirection.OUTBOUND],
                    contents=["重复一", "重复二"],
                    missing=(),
                ),
            ),
        )
        for name, xml, expected in cases:
            with self.subTest(case=name):
                view = messages._view_from_xml(page, xml, ref=None)
                self.assertEqual(
                    [item.boundary_clipped for item in view.messages],
                    expected["boundary_clipped"],
                )
                self.assertEqual(
                    [item.type for item in view.messages], expected["types"],
                )
                self.assertEqual(
                    [item.direction for item in view.messages], expected["directions"],
                )
                self.assertEqual(
                    [item.content for item in view.messages], expected["contents"],
                )
                self.assertEqual(view.missing_or_truncated, expected["missing"])
        missing_bounds = messages._view_from_xml(page, cases[1][1], ref=None)
        self.assertIsNone(missing_bounds.messages[-1].bounds)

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
                messages.MessageType.TEXT,
            ],
        )
        self.assertEqual(
            [message.content for message in view.messages],
            [
                "合成职位详情\n合成公司", "合成联系人名片", None, None, None,
                "12-29 21:54", "送达",
            ],
        )
        self.assertEqual(
            [message.direction for message in view.messages],
            [
                messages.MessageDirection.UNKNOWN, messages.MessageDirection.UNKNOWN,
                messages.MessageDirection.UNKNOWN, messages.MessageDirection.UNKNOWN,
                messages.MessageDirection.UNKNOWN, messages.MessageDirection.SYSTEM,
                messages.MessageDirection.SYSTEM,
            ],
        )

    def test_scroll_conversation_falls_back_from_card_blocked_gesture(self) -> None:
        """显式小步慢滚被大卡片区域吞掉时换落点有界重试并返回移动后的视口。"""

        class _BlockingDevice(_FakeDevice):
            """中心区域位于卡片上时不推进视口，落在边缘才推进。"""

            def swipe(self, x1, y1, x2, y2, duration_ms, *, timeout_s=5.0, parent_operation_id=None):
                """记录手势；仅当起点/终点避开卡片中心区域时推进快照。"""

                self._record(
                    "swipe", x1, y1, x2, y2, duration_ms,
                    timeout_s=timeout_s, parent_operation_id=parent_operation_id,
                )
                self.swipes.append((x1, y1, x2, y2, duration_ms))
                blocked = 180 <= x1 <= 900 and 800 <= min(y1, y2) and max(y1, y2) <= 1500
                if not blocked and self.advance_on_swipe:
                    self._advance()

        chat_header = (
            node(text="聊天") + node(resource_id="chat_input", class_="android.widget.EditText")
            + node(text="发送")
        )
        tail_xml = chat_viewport(
            chat_message(
                text="较新消息", direction="inbound", message_id="m2",
                bounds="[0,600][900,760]",
            ),
            header=chat_header,
            bounds="[0,100][1080,2000]", screen_bounds="[0,0][1080,2400]",
        )
        older_xml = chat_viewport(
            chat_message(
                text="较旧消息", direction="inbound", message_id="m1",
                bounds="[0,300][900,460]",
            )
            + chat_message(
                text="较新消息", direction="inbound", message_id="m2",
                bounds="[0,480][900,640]",
            ),
            header=chat_header,
            bounds="[0,100][1080,2000]", screen_bounds="[0,0][1080,2400]",
        )
        with device_context(
            _BlockingDevice, [tail_xml, older_xml], name="b3-scroll-blocked-card",
        ) as (_trace, device):
            result = messages.scroll_conversation(
                _actions(device), "up", deadline=1e12, operation_id="op-card-retry",
                swipe_fraction=0.1, swipe_duration_ms=900,
            )
        self.assertEqual([item.message_id for item in result.messages], ["m1", "m2"])
        self.assertEqual(len(device.swipes), 2)
        self.assertNotEqual(device.swipes[0][0], device.swipes[1][0])
        for swipe in device.swipes:
            self.assertTrue(100 <= swipe[1] <= 1990 and 100 <= swipe[3] <= 1990)
            self.assertEqual(swipe[4], 900)
        self.assertEqual(device.swipe_durations, [900, 900])

        with device_context(
            _BlockingDevice, [tail_xml], name="b3-scroll-blocked-bounded",
        ) as (_trace, device):
            unchanged = messages.scroll_conversation(
                _actions(device), "up", deadline=1e12, operation_id="op-card-bounded",
                swipe_fraction=0.1, swipe_duration_ms=900,
            )
        self.assertEqual(unchanged.messages[0].message_id, "m2")
        self.assertEqual(len(device.swipes), 3)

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
