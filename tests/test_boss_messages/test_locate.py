"""验证消息与会话定位的只读匹配与边界语义。"""

from __future__ import annotations

import unittest

from actions.boss import (
    BossActions,
    ConversationRef,
    PageKind,
    messages,
)
from tests.support.factories import device_context

from tests.test_boss_messages.helpers import (
    _messages_xml,
    _send_chat_xml,
    _FakeDevice,
    _conversation_list_xml,
)


class BossMessagesLocateTests(unittest.TestCase):
    """覆盖 locate_message/locate_conversation 的匹配、歧义、不支持页与零点击边界。"""

    def test_locate_message_finds_by_key_and_exact_content(self) -> None:
        """按消息显式 ID 或裁剪后完全相等的正文定位唯一消息，子串不命中，零点击。"""

        chat = _send_chat_xml(outbound=("第一条", "第二条"), message_ids=("m1", "m2"))
        with device_context(_FakeDevice, [chat], name='b3-locate-found') as (trace, device):
            actions = BossActions(device)
            by_key = actions.locate_message(timeout_s=2.0, message_key="m1")
            by_content = actions.locate_message(timeout_s=2.0, content="第二条")
            substring = actions.locate_message(timeout_s=2.0, content="第一")

        self.assertEqual(by_key.status, "found")
        self.assertEqual(by_key.page.kind, PageKind.CHAT)
        self.assertEqual(by_key.message.message_id, "m1")
        self.assertEqual(by_key.message.content, "第一条")
        self.assertEqual(by_key.matched_count, 1)
        self.assertEqual(by_key.target_key, messages._short_key("m1"))
        self.assertEqual(by_content.status, "found")
        self.assertEqual(by_content.message.message_id, "m2")
        self.assertEqual(by_content.message.content, "第二条")
        self.assertEqual(by_content.target_key, messages._short_key("第二条"))
        self.assertEqual(substring.status, "not_found")
        self.assertIsNone(substring.message)
        self.assertFalse(any(
            call[0] in {"tap", "swipe", "input_text", "prepare_text_input", "press_key", "long_press"}
            for call in device.calls
        ))

    def test_locate_message_reports_ambiguous_and_not_found(self) -> None:
        """相同正文的多条命中不挑一条，返回 ambiguous 与命中数；缺失返回 not_found。"""

        chat = _send_chat_xml(outbound=("重复", "重复"), message_ids=("d1", "d2"))
        with device_context(_FakeDevice, [chat], name='b3-locate-ambiguous') as (trace, device):
            actions = BossActions(device)
            ambiguous = actions.locate_message(timeout_s=2.0, content="重复")
            missing = actions.locate_message(timeout_s=2.0, message_key="missing")

        self.assertEqual(ambiguous.status, "ambiguous")
        self.assertIsNone(ambiguous.message)
        self.assertEqual(ambiguous.matched_count, 2)
        self.assertIsNone(ambiguous.target_key)
        self.assertEqual(missing.status, "not_found")
        self.assertIsNone(missing.message)
        self.assertEqual(missing.matched_count, 0)
        self.assertFalse(any(
            call[0] in {"tap", "swipe", "input_text", "prepare_text_input", "press_key", "long_press"}
            for call in device.calls
        ))

    def test_locate_message_enforces_chat_page_identity_and_page_only(self) -> None:
        """非聊天页/身份不符返回对应状态；空条件只证明聊天身份，所有场景零点击。"""
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        cases = (
            ("non_chat", _messages_xml(), dict(message_key="m1"), "unsupported_page"),
            ("identity", _send_chat_xml(contact="另一位联系人"),
             dict(ref=ref, message_key="m1"), "identity_mismatch"),
            ("page_only", _send_chat_xml(), dict(ref=ref), "found"),
        )
        for case, xml, kwargs, status in cases:
            with self.subTest(case=case), device_context(_FakeDevice, [xml], name="b3-locate-" + case) as (trace, device):
                result = BossActions(device).locate_message(timeout_s=2.0, **kwargs)
                self.assertEqual(result.status, status)
                self.assertIsNone(result.message)
                self.assertFalse(any(
                    call[0] in {"tap", "swipe", "input_text", "prepare_text_input", "press_key", "long_press"}
                    for call in device.calls
                ))
                if case == "page_only":
                    self.assertEqual(result.page.kind, PageKind.CHAT)
                    self.assertEqual(result.matched_count, 0)
                    self.assertIsNone(result.target_key)

    _NON_READ_CALLS = {"tap", "long_press", "input_text", "prepare_text_input"}

    def test_locate_conversation_searches_only_bounded_list_viewports(self) -> None:
        """覆盖当前命中、单向/双向翻页、到底未找到、歧义及非列表页，均不点击。"""
        cases = (
            ("current", [_conversation_list_xml(("张三",))], "found", 0, 1, ()),
            ("up", [_conversation_list_xml(("李四",)), _conversation_list_xml(("张三",))],
             "found", 1, 1, ("down",)),
            ("both", [_conversation_list_xml(("李四",)), _conversation_list_xml(("王五",), top=True),
                      _conversation_list_xml(("张三",))], "found", 2, 1, ("down", "up")),
            ("bottom", [_conversation_list_xml(("李四",)), _conversation_list_xml(("王五",), top=True),
                        _conversation_list_xml(("赵六",), bottom=True)], "not_found", 2, 0, ("down", "up")),
            ("ambiguous", [_conversation_list_xml(("张三", "张三"))], "ambiguous", 0, 2, ()),
            ("non_list", [_send_chat_xml()], "unsupported_page", 0, 0, ()),
        )
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        for case, snapshots, status, scans, matched, directions in cases:
            with self.subTest(case=case), device_context(_FakeDevice, snapshots, name="b3-locate-" + case) as (trace, device):
                result = BossActions(device).locate_conversation(ref, timeout_s=2.0)
                self.assertEqual(result.status, status)
                self.assertEqual(result.scans, scans)
                self.assertEqual(result.matched_count, matched)
                self.assertEqual(result.page.kind, PageKind.CHAT if case == "non_list" else PageKind.MESSAGES)
                self.assertFalse(result.budget_exhausted)
                if status == "found":
                    self.assertEqual(result.summary.ref.contact, "张三")
                else:
                    self.assertIsNone(result.summary)
                self.assertFalse(any(call[0] in self._NON_READ_CALLS for call in device.calls))
                swipes = [call for call in device.calls if call[0] == "swipe"]
                self.assertEqual(len(swipes), len(directions))
                for swipe, direction in zip(swipes, directions):
                    if direction == "down":
                        self.assertLess(swipe[2], swipe[4])
                    else:
                        self.assertGreater(swipe[2], swipe[4])
                if not directions:
                    self.assertFalse(any(call[0] == "swipe" for call in device.calls))


if __name__ == "__main__":
    unittest.main()
