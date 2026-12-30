"""验证 B2 文本发送、草稿保护与发送核验的合成回归。"""

from __future__ import annotations

import html
import time
import unittest

from hashlib import sha256
from unittest.mock import patch

from actions.boss import (
    BossActionError,
    BossActions,
    ConversationRef,
    PageKind,
    PageState,
    messages,
)
from actions.device.interface import DeviceError
from actions.device.text_input import InputMethodSession, restore_input_method
from tests.support.clock import ClockTestCase
from tests.support.factories import ctx, device_context
from tests.support.fakes import SnapshotDevice

from tests.test_boss_messages.helpers import (
    _send_chat_xml,
    _FakeDevice,
)


class _ImeCommandDevice(SnapshotDevice):
    """复用共享快照设备的输入法命令替身，记录合成命令且不访问真实 ADB。"""

    def __init__(self, trace, *, shown_reply: str) -> None:
        """保存 trace、默认输入法和 dumpsys 合成输出。"""

        super().__init__(trace, [], device_alias="ime-test")
        self.ime_shown_reply = shown_reply


class _KeyboardFakeDevice(_FakeDevice):
    """模拟输入法恢复后键盘仍弹出，以及滑到键盘区域会插入草稿字符。"""

    def __init__(
        self, trace, snapshots, *, ime_state_unknown: bool = False,
        keyboard_top: int = 1400,
    ) -> None:
        """绑定合成页面、键盘区域与输入法状态读取行为。"""

        super().__init__(trace, snapshots)
        self.advance_on_swipe = False
        self.keyboard_shown = False
        self.keyboard_top = keyboard_top
        self.ime_state_unknown = ime_state_unknown
        self.dismiss_attempts = 0
        self.polluted_draft = ""
        self.previous_ime = "com.example.flyime/.ImeService"
        self.selected_ime = "com.android.adbkeyboard/.AdbIME"

    def prepare_text_input(
        self, keyboard_package: str, *, timeout_s: float, parent_operation_id: str | None = None,
    ) -> InputMethodSession:
        """记录输入法准备并返回可恢复的真实会话对象。"""

        self.calls.append(("prepare_text_input", keyboard_package, parent_operation_id))
        self.keyboard_shown = True
        return InputMethodSession(self.previous_ime, self.selected_ime, False, True)

    def restore_text_input(
        self, session: InputMethodSession, *, timeout_s: float = 5.0,
        parent_operation_id: str | None = None,
    ) -> None:
        """调用真实恢复实现并模拟恢复默认输入法后键盘仍弹出。"""

        self.calls.append(("restore_text_input", session, parent_operation_id))
        restore_input_method(
            self, session, timeout_s=timeout_s, parent_operation_id=parent_operation_id,
        )

    def _run_device_command(
        self, operation, args, *, timeout_s, started_at=None,
        parent_operation_id=None, minimum_runtime_s=0.0, output="text",
        may_have_side_effects=False,
    ):
        """响应输入法恢复/查询/收起命令，不访问真实设备。"""

        if operation == "restore_input_method" and list(args[:3]) == ["shell", "ime", "set"]:
            self.keyboard_shown = True
            return ""
        if operation == "verify_input_method_restore":
            return self.previous_ime
        if operation == "disable_temporary_input_method":
            return ""
        if operation == "read_input_method_shown":
            if self.ime_state_unknown:
                return "InputMethodManagerService dump without shown field"
            return f"  mInputShown={'true' if self.keyboard_shown else 'false'}"
        if operation == "dismiss_input_method":
            self.dismiss_attempts += 1
            if list(args[-1:]) == ["BACK"]:
                self.keyboard_shown = False
            return ""
        raise AssertionError(f"unexpected command {operation}")

    def _append_draft_to_current_chat(self) -> None:
        """在当前合成聊天输入框写入被键盘误触的草稿字符。"""

        if self.snapshots:
            current = self.snapshots[self.index]
            if isinstance(current, str) and 'text="" bounds=' in current:
                self.snapshots[self.index] = current.replace(
                    'text="" bounds=', 'text="5" bounds=', 1,
                )

    def swipe(
        self, x1: int, y1: int, x2: int, y2: int, duration_ms: int,
        *, timeout_s: float = 5.0, parent_operation_id: str | None = None,
    ) -> None:
        """记录滑动；键盘可见且滑入键盘区域时模拟插入数字 5 草稿。"""

        self._record(
            "swipe", x1, y1, x2, y2, duration_ms,
            timeout_s=timeout_s, parent_operation_id=parent_operation_id,
        )
        if self.keyboard_shown and max(y1, y2) >= self.keyboard_top:
            self.polluted_draft += "5"
            self._append_draft_to_current_chat()


def _bounded_chat_xml(**kwargs) -> str:
    """构造带聊天视口边界（位于键盘上方）的合成聊天页。"""

    return _send_chat_xml(**kwargs).replace(
        "<hierarchy>", '<hierarchy bounds="[0,100][1080,1300]">', 1,
    )


class BossMessagesSendTextTests(ClockTestCase):
    """覆盖 send_text 的输入核验、草稿保护、发送前预留、单次发送与 unknown 边界。"""

    def test_send_text_verifies_exact_draft_and_new_outbound_delta_once(self) -> None:
        """保留同文历史消息，通过新增消息数量证明本轮只发送一次。"""

        greeting = "您好，我关注这个岗位。"
        chat_before = _send_chat_xml(outbound=(greeting,))
        chat_draft = _send_chat_xml(input_text=greeting, outbound=(greeting,))
        chat_after = _send_chat_xml(outbound=(greeting, greeting))
        with device_context(_FakeDevice, [chat_before, chat_draft, chat_after], name='b2-send-delta') as (trace, device):
            result = BossActions(device).send_text(
                ConversationRef(contact="张三", company="示例公司", job="后端工程师"),
                greeting,
                keyboard_package="com.android.adbkeyboard",
                timeout_s=10.0,
                before_send=lambda: self.fail("明确全文不应调用视觉钩子"),
            )

        self.assertEqual(result.status, "performed")
        self.assertEqual(result.new_outbound_messages, 1)
        self.assertEqual(result.input_method_prepare, "prepared")
        self.assertEqual(result.input_method_restore, "restored")
        self.assertEqual(result.ui_xml, chat_after)
        self.assertNotIn(chat_after, repr(result))
        self.assertEqual(
            [call[1] for call in device.calls if call[0] == "input_text"], [greeting],
        )
        taps = [call for call in device.calls if call[0] == "tap"]
        self.assertEqual(len(taps), 2)
        self.assertEqual(taps[-1][1:3], (990, 2075))

    def test_send_text_multiple_new_same_text_outbounds_remain_unknown(self) -> None:
        """同文历史存在但一次出现多条新增同文出站时仍保持 unknown，不猜测发送成功。"""

        greeting = "您好，我关注这个岗位。"
        chat_before = _send_chat_xml(outbound=("旧消息",), message_ids=("old",))
        chat_draft = _send_chat_xml(
            input_text=greeting, outbound=("旧消息",), message_ids=("old",),
        )
        chat_after = _send_chat_xml(
            outbound=("旧消息", greeting, greeting),
            message_ids=("old", "new-1", "new-2"),
        )
        with device_context(
            _FakeDevice, [chat_before, chat_draft, chat_after], name="b2-ambiguous-new-outbound",
        ) as (trace, device):
            result = BossActions(device).send_text(
                ConversationRef(contact="张三", company="示例公司", job="后端工程师"),
                greeting, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
            )
        self.assertEqual(result.status, "unknown")
        self.assertEqual(result.reason, "new_outbound_message_ambiguous")
        self.assertEqual(result.new_outbound_messages, 0)
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

    def test_send_text_verifies_multiline_outbound_as_one_exact_message(self) -> None:
        """整段匹配单条新增气泡，支持普通多行与空行且排除旧同文。"""

        cases = (
            ("single", "完整正文", "performed"),
            ("multiple", "第一行\n第二行", "performed"),
            ("blank_line", "第一段\n\n第二段", "performed"),
        )
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        for name, text, expected in cases:
            old = _send_chat_xml(outbound=(text,), message_ids=("old-same",))
            draft = _send_chat_xml(input_text=text, outbound=(text,), message_ids=("old-same",))
            after = _send_chat_xml(outbound=(text, text), message_ids=("old-same", "new-same"))
            with self.subTest(case=name), device_context(
                _FakeDevice, [old, draft, after], name=f"b2-multiline-{name}",
            ) as (_trace, device):
                result = BossActions(device).send_text(
                    ref, text, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
                )
            self.assertEqual(result.status, expected, f"{name}: {result.reason}")
            self.assertEqual(result.new_outbound_messages, 1)
            self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

    def test_send_text_before_send_review_blocks_send_click(self) -> None:
        """输入读回不一致且视觉兜底拒绝时不点击发送，并返回明确原因。"""

        greeting = "您好，我关注这个岗位。"
        chat_before = _send_chat_xml()
        chat_draft = _send_chat_xml(input_text="合成读回歧义")
        with device_context(_FakeDevice, [chat_before, chat_draft, chat_draft], name='b2-send-review') as (trace, device):
            result = BossActions(device).send_text(
                ConversationRef(contact="张三", company="示例公司", job="后端工程师"),
                greeting,
                keyboard_package="com.android.adbkeyboard",
                timeout_s=10.0,
                before_send=lambda: False,
            )
            taps = [call for call in device.calls if call[0] == "tap"]

        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.reason, "input_review_rejected")
        self.assertEqual(result.new_outbound_messages, 0)
        self.assertEqual([call[1] for call in device.calls if call[0] == "input_text"], [greeting])
        self.assertEqual([call[1:3] for call in taps], [(450, 2075)])

    def test_send_text_always_runs_pre_click_check_after_input_review(self) -> None:
        """精确输入与视觉救援路径均先完成输入审核，再无条件执行发送前核对。"""

        text = "合成回复"
        for name, input_text, before_send in (
            ("exact", text, None),
            ("rescued", "读回歧义", True),
        ):
            events = []

            def freshness() -> bool:
                """记录最后 freshness 核对。"""

                events.append("freshness")
                return False

            def visual_review() -> bool:
                """记录歧义输入的视觉救援。"""

                events.append("visual")
                return True

            snapshots = [_send_chat_xml(), _send_chat_xml(input_text=input_text)]
            with self.subTest(case=name), device_context(
                _FakeDevice, snapshots, name=f"b2-pre-click-{name}",
            ) as (_trace, device):
                result = BossActions(device).send_text(
                    ConversationRef(contact="张三", company="示例公司", job="后端工程师"),
                    text, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
                    before_send=visual_review if before_send else None,
                    on_input_verified=freshness,
                )
            self.assertEqual(events, ["visual", "freshness"] if name == "rescued" else ["freshness"])
            self.assertEqual(result.status, "not_performed")
            self.assertEqual(result.reason, "input_review_rejected")
            self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)

    def test_send_text_ambiguous_input_can_be_rescued_before_single_send(self) -> None:
        """读回不一致经零参视觉钩子放行，先写预留再只点一次发送并核验出站。"""

        greeting = "您好，我关注这个岗位。"
        events = []

        def rescue() -> bool:
            """模拟截图模型明确确认输入全文。"""

            events.append("rescue")
            return True

        def verified() -> bool:
            """模拟发送前预留写入成功。"""

            events.append("verified")
            return True

        with device_context(_FakeDevice, [
                _send_chat_xml(), _send_chat_xml(input_text="合成读回歧义"),
                _send_chat_xml(outbound=(greeting,)),
            ], name='b2-input-rescue') as (trace, device):
            result = BossActions(device).send_text(
                ConversationRef(contact="张三", company="示例公司", job="后端工程师"),
                greeting, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
                before_send=rescue, on_input_verified=verified,
            )
        self.assertEqual(events, ["rescue", "verified"])
        self.assertEqual(result.status, "performed")
        self.assertEqual(result.new_outbound_messages, 1)
        self.assertEqual([call[1:3] for call in device.calls if call[0] == "tap"],
                         [(450, 2075), (990, 2075)])

    def test_send_text_preserves_draft_and_does_not_send_on_identity_mismatch(self) -> None:
        """已有草稿或身份不符时不准备输入法、不点击、不输入。"""
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        cases = (
            ("draft", _send_chat_xml(input_text="用户已有草稿"), "draft_present"),
            ("identity", _send_chat_xml(contact="另一位联系人"), "identity_mismatch"),
        )
        for case, xml, reason in cases:
            with self.subTest(case=case), device_context(_FakeDevice, [xml], name="b2-" + case) as (trace, device):
                with self.assertRaises(BossActionError) as raised:
                    BossActions(device).send_text(
                        ref, "新招呼", keyboard_package="com.android.adbkeyboard", timeout_s=1.0,
                    )
                self.assertEqual(raised.exception.reason, reason)
                self.assertFalse(any(
                    call[0] in {"tap", "input_text", "prepare_text_input"} for call in device.calls
                ))

    def test_send_text_replaces_only_verified_failed_auto_draft(self) -> None:
        """只替换调用方已核实哈希的旧自动草稿；未知草稿仍保持 draft_present。"""

        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        old_draft = "旧自动招呼，先前未发送"
        new_text = "新自动回复内容"
        allowed = (sha256(old_draft.strip().encode("utf-8")).hexdigest(),)
        old_chat = _send_chat_xml(input_text=old_draft)
        new_chat = _send_chat_xml(input_text=new_text)
        sent_chat = _send_chat_xml(outbound=(new_text,))
        with device_context(
            _FakeDevice, [old_chat, new_chat, sent_chat],
            name="b2-replace-known-draft",
        ) as (trace, device):
            result = BossActions(device).send_text(
                ref, new_text, keyboard_package="com.android.adbkeyboard",
                timeout_s=10.0, replace_verified_draft_sha256=allowed,
            )
        self.assertEqual(result.status, "performed")
        self.assertEqual(result.new_outbound_messages, 1)
        inputs = [call for call in device.calls if call[0] == "input_text"]
        self.assertEqual([call[1] for call in inputs], [new_text])
        self.assertEqual(device.input_replace_flags, [True])
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

        with device_context(_FakeDevice, [old_chat], name="b2-replace-unknown-draft") as (trace, device):
            with self.assertRaises(BossActionError) as raised:
                BossActions(device).send_text(
                    ref, new_text, keyboard_package="com.android.adbkeyboard",
                    timeout_s=10.0,
                    replace_verified_draft_sha256=(sha256("别的草稿".encode("utf-8")).hexdigest(),),
                )
        self.assertEqual(raised.exception.reason, "draft_present")
        self.assertFalse(any(
            call[0] in {"tap", "input_text", "prepare_text_input"} for call in device.calls
        ))

    def test_send_text_requires_confirmed_draft_hash_until_input(self) -> None:
        """用户确认的草稿哈希在发送前两次读屏都须仍精确存在，否则零输入零点击。"""

        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        old_draft = "合成用户确认清空的旧草稿"
        other_draft = "合成期间改成的陌生草稿"
        new_text = "合成替换后的回复"
        old_hash = sha256(old_draft.encode("utf-8")).hexdigest()
        old_chat = _send_chat_xml(input_text=old_draft)
        new_chat = _send_chat_xml(input_text=new_text)
        sent_chat = _send_chat_xml(outbound=(new_text,))

        with device_context(
            _FakeDevice, [old_chat, new_chat, sent_chat],
            name="b2-required-draft-replace",
        ) as (trace, device):
            result = BossActions(device).send_text(
                ref, new_text, keyboard_package="com.android.adbkeyboard",
                timeout_s=10.0,
                replace_verified_draft_sha256=(old_hash,),
                required_replace_draft_sha256=old_hash,
            )
        self.assertEqual(result.status, "performed")
        inputs = [call for call in device.calls if call[0] == "input_text"]
        self.assertEqual([call[1] for call in inputs], [new_text])
        self.assertEqual(device.input_replace_flags, [True])
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

        cases = (
            ("changed_before_read", [_send_chat_xml(input_text=other_draft)]),
            ("missing_before_read", [_send_chat_xml()]),
        )
        for name, snapshots in cases:
            with self.subTest(case=name), device_context(
                _FakeDevice, snapshots, name="b2-required-draft-" + name,
            ) as (trace, device):
                with self.assertRaises(BossActionError) as raised:
                    BossActions(device).send_text(
                        ref, new_text, keyboard_package="com.android.adbkeyboard",
                        timeout_s=10.0,
                        replace_verified_draft_sha256=(old_hash,),
                        required_replace_draft_sha256=old_hash,
                    )
                self.assertEqual(raised.exception.reason, "draft_present")
                self.assertFalse(any(
                    call[0] in {"tap", "input_text", "prepare_text_input"}
                    for call in device.calls
                ))

        refresh_cases = (
            ("changed_before_input", [old_chat, _send_chat_xml(input_text=other_draft)]),
            ("missing_before_input", [old_chat, _send_chat_xml()]),
        )
        for name, dump_snapshots in refresh_cases:
            with self.subTest(case=name), device_context(
                _FakeDevice, [old_chat], name="b2-required-refresh-" + name,
            ) as (trace, device):
                device.dump_snapshots = dump_snapshots
                result = BossActions(device).send_text(
                    ref, new_text, keyboard_package="com.android.adbkeyboard",
                    timeout_s=10.0,
                    replace_verified_draft_sha256=(old_hash,),
                    required_replace_draft_sha256=old_hash,
                )
                self.assertEqual((result.status, result.reason), ("not_performed", "draft_present"))
                self.assertFalse(any(
                    call[0] in {"tap", "input_text"} for call in device.calls
                ))

    def test_chat_input_draft_sha256_ignores_empty_and_invalid_xml(self) -> None:
        """残留草稿识别只返回唯一非空输入框哈希，不返回空输入或损坏 XML 的哈希。"""

        self.assertEqual(
            messages.chat_input_draft_sha256(_send_chat_xml(input_text="合成草稿")),
            sha256("合成草稿".encode("utf-8")).hexdigest(),
        )
        self.assertIsNone(messages.chat_input_draft_sha256(_send_chat_xml()))
        self.assertIsNone(messages.chat_input_draft_sha256("<hierarchy/>"))
        self.assertIsNone(messages.chat_input_draft_sha256("<"))
        self.assertIsNone(messages.chat_input_draft_sha256(None))

    def test_send_text_verify_identity_false_sends_by_context_only(self) -> None:
        """未读回复不按列表身份拦截：联系人/公司/职位全不同仍发送成功。"""

        greeting = "您好，我关注这个岗位。"
        other_identity = {"contact": "李四", "company": "另一家公司", "job": "另一个职位"}
        chat_before = _send_chat_xml(**other_identity)
        chat_draft = _send_chat_xml(input_text=greeting, **other_identity)
        chat_after = _send_chat_xml(outbound=(greeting,), **other_identity)
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        with device_context(_FakeDevice, [chat_before, chat_draft, chat_after], name='b2-send-context-only') as (trace, device):
            result = messages.send_text(
                BossActions(device), ref, greeting,
                keyboard_package="com.android.adbkeyboard",
                deadline=time.monotonic() + 10.0,
                operation_id="offline-send-context-only",
                verify_identity=False,
            )

        self.assertEqual(result.status, "performed")
        self.assertEqual(result.new_outbound_messages, 1)
        self.assertEqual(result.input_method_restore, "restored")

    def test_send_text_treats_real_reply_placeholder_as_empty_input(self) -> None:
        """真机输入框占位不算草稿；仍拦截真实草稿。

        “回复消息”“和Ta聊一聊~”（含全角变体）按整段相等识别为空；包含该字样
        但另有内容的真实草稿保持原文并返回``draft_present``，不点击、不输入、
        不准备输入法。
        """

        greeting = "您好，我关注这个岗位。"
        real_field = {"input_resource_id": "com.hpbr.bosszhipin:id/editText_with_scrollbar"}
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")

        for placeholder in ("回复消息", "和Ta聊一聊~", "和Ta聊一聊～"):
            with self.subTest(placeholder=placeholder), device_context(_FakeDevice, [
                    _send_chat_xml(input_text=placeholder, **real_field),
                    _send_chat_xml(input_text=greeting, **real_field),
                    _send_chat_xml(outbound=(greeting,), **real_field),
                ], name='b2-reply-placeholder') as (trace, device):
                result = BossActions(device).send_text(
                    ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
                )
                taps = [call for call in device.calls if call[0] == "tap"]

            self.assertEqual(result.status, "performed")
            self.assertIsNone(result.reason)
            self.assertEqual(result.new_outbound_messages, 1)
            self.assertEqual(
                [call[1] for call in device.calls if call[0] == "input_text"], [greeting],
            )
            self.assertEqual(len(taps), 2)

        for draft in ("回复消息，您好", "和Ta聊一聊~ 我在补充一句", "用户已有草稿"):
            with self.subTest(draft=draft), device_context(_FakeDevice, [_send_chat_xml(input_text=draft, **real_field)], name='b2-reply-placeholder-draft') as (trace, device):
                with self.assertRaises(BossActionError) as raised:
                    BossActions(device).send_text(
                        ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=1.0,
                    )

            self.assertEqual(raised.exception.reason, "draft_present")
            self.assertFalse(any(
                call[0] in {"tap", "input_text", "prepare_text_input"} for call in device.calls
            ))

    def test_send_text_confirms_exact_tail_outbound_when_extra_rows_appear(self) -> None:
        """无稳定 ID 且同屏多出非出站行时，全文一致的尾部出站仍可确认为 performed。

        兜底只要求唯一新增出站整段等于本次文本、位于最新尾部、输入框已恢复为空
        且无失败/发送中状态；输入框未清空时不得据此判定成功。
        """

        before = _send_chat_xml(outbound=("旧消息",), message_ids=("old",))
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        for label, greeting in (
            ("single", "您好，我关注这个岗位。"),
            ("multiline", "第一行\n第二行\n\n第三行"),
        ):
            draft = _send_chat_xml(input_text=greeting, outbound=("旧消息",), message_ids=("old",))
            encoded = html.escape(greeting, quote=True).replace("\n", "&#10;")
            added_rows = (
                '<node resource-id="message_item" data-id="receipt" direction="inbound" type="text">'
                '<node text="对方回执"/></node>'
                f'<node resource-id="message_item" direction="outbound" type="text">'
                f'<node text="{encoded}"/></node>'
            )
            header_without_messages = before.split('<node resource-id="message_item"', 1)[0]
            after_confirmed = f"{header_without_messages}{added_rows}</hierarchy>"
            after_draft_left = _send_chat_xml(
                input_text=greeting, outbound=("旧消息",), message_ids=("old",),
            ).replace("</hierarchy>", f"{added_rows}</hierarchy>")
            cases = (
                ("consumed", after_confirmed, "performed", 1),
                ("draft", after_draft_left, "unknown", 0),
            )
            for name, after, expected_status, expected_count in cases:
                with self.subTest(text=label, case=name), device_context(
                    _FakeDevice, [before, draft, after], name=f"b2-exact-tail-{label}-{name}",
                ) as (_trace, device):
                    result = BossActions(device).send_text(
                        ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
                    )

                self.assertEqual(result.status, expected_status)
                self.assertEqual(result.new_outbound_messages, expected_count)
                self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

    def test_send_text_unknown_history_and_restore_failure_are_reported_separately(self) -> None:
        """历史同文不能证明本轮发送，恢复失败也不覆盖已核验发送结果。"""

        greeting = "你好"
        snapshots = [
            _send_chat_xml(outbound=(greeting,)),
            _send_chat_xml(input_text=greeting, outbound=(greeting,)),
            _send_chat_xml(outbound=(greeting,)),
        ]
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        with device_context(_FakeDevice, snapshots, name='b2-send-unknown') as (trace, device):
            result = BossActions(device).send_text(
                ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
            )
        self.assertEqual(result.status, "unknown")
        self.assertEqual(result.new_outbound_messages, 0)
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

        with device_context(_FakeDevice, [
                _send_chat_xml(),
                _send_chat_xml(input_text=greeting),
                _send_chat_xml(outbound=(greeting,)),
            ], name='b2-restore-failed') as (trace, device):
            device.restore_error = DeviceError(operation="restore_text_input", reason="restore_failed")
            result = BossActions(device).send_text(
                ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
            )
        self.assertEqual(result.status, "performed")
        self.assertEqual(result.new_outbound_messages, 1)
        self.assertEqual(result.input_method_restore, "failed")

    def test_restore_input_method_dismisses_keyboard_only_when_confirmed_shown(self) -> None:
        """恢复输入法后仅在 dumpsys 明确可见时按一次 BACK；隐藏或未知不误触返回。"""

        session = InputMethodSession(
            "com.example.flyime/.ImeService", "com.android.adbkeyboard/.AdbIME",
            enabled_here=False, changed_here=True,
        )
        cases = (
            ("shown", "  mInputShown=true", True),
            ("hidden", "  mInputShown=false", False),
            ("unknown", "InputMethodManagerService dump", False),
            ("conflict", "  mInputShown=true\n  mInputShown=false", False),
        )
        for name, shown_reply, expected_dismiss in cases:
            with self.subTest(case=name), ctx(f"ime-restore-{name}") as trace:
                device = _ImeCommandDevice(trace, shown_reply=shown_reply)
                restore_input_method(device, session, timeout_s=5.0)
                dismisses = [
                    command for command in device.commands
                    if command[0] == "dismiss_input_method"
                ]
                self.assertEqual(len(dismisses), int(expected_dismiss))
                if expected_dismiss:
                    self.assertEqual(
                        dismisses[0][1], ("shell", "input", "keyevent", "BACK"),
                    )

    def test_send_text_restores_keyboard_and_post_send_scroll_keeps_empty_input(self) -> None:
        """恢复默认输入法后键盘仍弹出时安全收起，后续核对滚动不污染输入框。"""

        greeting = "您好，我关注这个岗位。"
        snapshots = [
            _bounded_chat_xml(),
            _bounded_chat_xml(input_text=greeting),
            _bounded_chat_xml(outbound=(greeting,)),
        ]
        with device_context(_KeyboardFakeDevice, snapshots, name="b2-keyboard-restore") as (_trace, device):
            actions = BossActions(device)
            result = actions.send_text(
                ConversationRef(contact="张三", company="示例公司", job="后端工程师"),
                greeting, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
            )
            self.assertEqual(result.status, "performed")
            self.assertFalse(device.keyboard_shown)
            self.assertEqual(device.dismiss_attempts, 1)
            view = actions.scroll_conversation("down", timeout_s=5.0)
        self.assertEqual(device.polluted_draft, "")
        self.assertTrue(messages.chat_input_is_empty(view.ui_xml))
        self.assertEqual(
            messages.chat_input_draft_sha256(view.ui_xml), None,
        )

    def test_restore_state_unknown_scroll_stays_above_keyboard_without_draft(self) -> None:
        """恢复后无法确认键盘隐藏时不误按 BACK，滚动限定在聊天视口内不产生草稿。"""

        greeting = "您好，我关注这个岗位。"
        snapshots = [
            _bounded_chat_xml(),
            _bounded_chat_xml(input_text=greeting),
            _bounded_chat_xml(outbound=(greeting,)),
        ]
        with device_context(
            _KeyboardFakeDevice, snapshots, name="b2-keyboard-unknown",
        ) as (_trace, device):
            device.ime_state_unknown = True
            actions = BossActions(device)
            result = actions.send_text(
                ConversationRef(contact="张三", company="示例公司", job="后端工程师"),
                greeting, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
            )
            self.assertEqual(result.status, "performed")
            self.assertTrue(device.keyboard_shown)
            self.assertEqual(device.dismiss_attempts, 0)
            view = actions.scroll_conversation("down", timeout_s=5.0)
            swipes = [call for call in device.calls if call[0] == "swipe"]
        self.assertEqual(device.polluted_draft, "")
        self.assertTrue(messages.chat_input_is_empty(view.ui_xml))
        self.assertEqual(len(swipes), 1)
        self.assertLess(swipes[0][2], device.keyboard_top)
        self.assertLess(swipes[0][4], device.keyboard_top)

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
        with device_context(_FakeDevice, [anchor_before, anchor_draft, older_same_text_after], name='b2-send-scrolled-history') as (trace, device):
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
        with device_context(_FakeDevice, [before, draft, after], name='b2-old-state-change') as (trace, device):
            result = BossActions(device).send_text(
                ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=6.0,
            )
        self.assertEqual(result.status, "unknown")
        self.assertEqual(result.new_outbound_messages, 0)
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

    def test_send_text_accepts_independent_delivered_status_row_after_outbound(self) -> None:
        """发送后仅追加无方向独立 tv_status 已送达元数据行时仍 performed 且送达状态可解析。"""

        greeting = "合成的独立送达状态回复"
        before = _send_chat_xml(outbound=("旧消息",), message_ids=("old",))
        draft = _send_chat_xml(
            input_text=greeting, outbound=("旧消息",), message_ids=("old",),
        )
        after = _send_chat_xml(
            outbound=("旧消息", greeting), message_ids=("old", "new"),
        ).replace(
            "</hierarchy>",
            '<node resource-id="message_item"><node resource-id="tv_status" '
            'text="已送达" bounds="[820,620][1000,660]"/></node></hierarchy>',
            1,
        )
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        with device_context(_FakeDevice, [before, draft, after], name='b2-send-status-row') as (trace, device):
            result = BossActions(device).send_text(
                ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=6.0,
            )
        self.assertEqual(result.status, "performed", result.reason)
        self.assertIsNone(result.reason)
        self.assertEqual(result.new_outbound_messages, 1)
        view = messages._view_from_xml(
            PageState(PageKind.CHAT, "com.hpbr.bosszhipin", ".ChatActivity"),
            after, ref,
        )
        self.assertEqual(
            [(message.content, message.delivery_status) for message in view.messages],
            [("旧消息", None), (greeting, "delivered")],
        )

    def test_send_text_does_not_dispatch_restore_after_absolute_deadline(self) -> None:
        """设备超期返回时，不再用最小正超时突破调用方总截止时间。"""

        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        clock = {"now": 100.0}
        with device_context(_FakeDevice, [_send_chat_xml()], name='b2-absolute-deadline') as (trace, device):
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

    def test_send_text_rejects_failure_marker_and_insufficient_restore_budget(self) -> None:
        """发送失败状态不算已发送，且没有恢复预留时不准备或点击发送。"""

        greeting = "您好，我关注这个岗位。"
        failed = _send_chat_xml(outbound=(greeting, greeting)).replace(
            '<node text="您好，我关注这个岗位。"/>',
            '<node text="您好，我关注这个岗位。"/><node resource-id="message_status" text="发送失败"/>',
        )
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        with device_context(_FakeDevice, [
                _send_chat_xml(), _send_chat_xml(input_text=greeting), failed,
            ], name='b2-send-failure') as (trace, device):
            result = BossActions(device).send_text(
                ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
            )
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.reason, "send_failed")
        self.assertEqual(result.new_outbound_messages, 0)

        with device_context(_FakeDevice, [_send_chat_xml()], name='b2-send-reserve') as (trace, device):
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
        with device_context(_FakeDevice, [
                _send_chat_xml(), _send_chat_xml(input_text=greeting), sending,
            ], name='b2-send-pending') as (trace, device):
            result = BossActions(device).send_text(
                ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=6.0,
            )

        self.assertEqual(result.status, "unknown")
        self.assertEqual(result.reason, "send_pending_unconfirmed")
        self.assertEqual(result.new_outbound_messages, 0)

    def test_send_text_observation_timeout_returns_unknown_with_single_send_click(self) -> None:
        """点击后始终无新增出站时按保留预算到期返回 unknown，只点一次发送并可恢复输入法。"""

        greeting = "合成回复"
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        clock = {"now": 100.0}

        def fake_sleep(seconds: float) -> None:
            """推进合成单调时钟，避免测试真实等待。"""

            clock["now"] += seconds

        with device_context(_FakeDevice, [
                _send_chat_xml(), _send_chat_xml(input_text=greeting),
                _send_chat_xml(input_text=greeting),
            ], name='b2-send-observation-timeout') as (_trace, device):
            with patch("actions.boss.messages.time.monotonic", side_effect=lambda: clock["now"]), \
                    patch("actions.boss.messages.time.sleep", side_effect=fake_sleep):
                result = messages.send_text(
                    BossActions(device), ref, greeting,
                    keyboard_package="com.android.adbkeyboard",
                    deadline=106.0, operation_id="offline-observation-timeout",
                )

        self.assertEqual(result.status, "unknown")
        self.assertIn(result.reason, {"new_outbound_message_unconfirmed", "timeout"})
        self.assertEqual(result.new_outbound_messages, 0)
        self.assertEqual(result.input_method_restore, "restored")
        self.assertEqual(len([call for call in device.calls if call[0] == "input_text"]), 1)
        taps = [call for call in device.calls if call[0] == "tap"]
        self.assertEqual(len(taps), 2)
        self.assertEqual(taps[-1][1:3], (990, 2075))


if __name__ == "__main__":
    unittest.main()
