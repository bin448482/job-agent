"""验证打开会话的点击边界、会话身份校验与列表复用重试语义。"""

from __future__ import annotations

import tempfile
import unittest

from hashlib import sha256
from unittest.mock import patch

from actions.boss import (
    BossActionError,
    BossActions,
    ConversationRef,
    PageKind,
    messages,
)
from actions.device.trace import TraceContext
from tests.support.clock import ClockTestCase
from tests.support.factories import (
    ctx,
    device_context,
    page_state,
)

from tests.test_boss_messages.helpers import (
    _messages_xml,
    _borderless_row_list_xml,
    _chat_xml,
    _FakeDevice,
    _FakeClock,
    _actions,
    _conversation_list_xml,
)


class BossMessagesConversationOpenTests(ClockTestCase):
    """覆盖 open_conversation 的角标消耗、身份核对、列表复用、有界读取与重试边界。"""

    def test_open_conversation_marks_possible_unread_consumption(self) -> None:
        """打开带未读角标的会话后明确记录角标可能消耗。"""

        with device_context(_FakeDevice, [_messages_xml(), _chat_xml()], name='b3-open') as (trace, device):
            listing = messages.read_conversation_list(_actions(device), deadline=1e12, operation_id="op-5")
            result = messages.open_conversation(
                _actions(device), listing.items[0].ref, deadline=1e12, operation_id="op-6"
            )

        self.assertEqual(result.unread_effect, "may_have_been_consumed")
        self.assertEqual(result.messages[0].direction, messages.MessageDirection.INBOUND)
        self.assertEqual(result.messages[1].type, messages.MessageType.CARD)

    def test_row_bounds_cover_full_row_for_open_click(self) -> None:
        """行容器缺 bounds 或只覆盖窄姓名时，点击点落在整行水平中心。"""

        cases = (
            ("missing", None),
            ("narrow", "[228,955][371,1014]"),
        )
        with tempfile.TemporaryDirectory() as log_dir:
            for index, (name, row_bounds) in enumerate(cases):
                with self.subTest(case=name):
                    trace = TraceContext.create(f"b3-row-region-{index}", log_dir=log_dir)
                    device = _FakeDevice(trace, [_borderless_row_list_xml(row_bounds=row_bounds), _chat_xml()])
                    actions = BossActions(device)
                    listing = actions.read_conversation_list(timeout_s=2.0)
                    summary = listing.items[0]
                    # 纵向范围取 tv_name/tv_msg/tv_time_v2 的最小顶到最大底。
                    self.assertEqual(summary.bounds, (0, 955, 1080, 1066))
                    # 高度 111px 且在视口内，完整性判断随推导 bounds 成立。
                    self.assertEqual(summary.unread_evidence, "badge_container_ambiguous")
                    self.assertNotIn("row_incomplete_or_clipped", summary.row_evidence)
                    actions.open_conversation(summary.ref, timeout_s=2.0)

                    tap = next(call for call in device.calls if call[0] == "tap")
                    self.assertEqual((tap[1], tap[2]), (540, 1010))

    def test_open_ambiguous_reference_does_not_tap(self) -> None:
        """身份歧义在派发点击前失败。"""

        with device_context(_FakeDevice, [_messages_xml(duplicate=True)], name='b3-ambiguous') as (trace, device):
            with self.assertRaises(BossActionError) as raised:
                messages.open_conversation(
                    _actions(device), "张三", deadline=1e12, operation_id="op-7"
                )

        self.assertEqual(raised.exception.reason, "target_ambiguous")
        self.assertNotIn("tap", [call[0] for call in device.calls])

    def test_reference_identity_overrides_stale_locator_and_system_rows_are_not_opened(self) -> None:
        """会话重定位依赖身份字段，旧坐标不能改指他人，系统通知不按 HR 打开。"""

        digest = sha256("合成预览".encode()).hexdigest()
        target = ConversationRef(contact="张三", message_id=digest)
        identity_cases = (
            (ConversationRef(contact="张三", message_id=digest, job="不同职位"), True),
            (ConversationRef(contact="张三", message_id=sha256("新预览".encode()).hexdigest()), False),
            (ConversationRef(contact="李四", message_id=digest), False),
            (ConversationRef(contact="张三"), False),
        )
        for ref, expected_match in identity_cases:
            with self.subTest(identity=ref):
                self.assertEqual(messages.matches_conversation_ref(
                    messages.ConversationSummary(ref=ref), target), expected_match)

        job_target = ConversationRef(contact="张三", job="合成职位", message_id=digest)
        job_cases = (
            # 无公司时联系人+职位为身份：预览变化仍匹配，职位不同则不匹配。
            (ConversationRef(contact="张三", job="合成职位",
                             message_id=sha256("新预览".encode()).hexdigest()), True),
            (ConversationRef(contact="张三", job="其他职位", message_id=digest), False),
            (ConversationRef(contact="张三", job="合成职位"), True),
        )
        for ref, expected_match in job_cases:
            with self.subTest(job_identity=ref):
                self.assertEqual(messages.matches_conversation_ref(
                    messages.ConversationSummary(ref=ref), job_target), expected_match)

        cases = (
            (ConversationRef(contact="其他联系人", locator="bounds:0,100,1000,300"), "target_unavailable"),
            (ConversationRef(contact="通知", message_id=sha256("发布了新职位".encode()).hexdigest()), "unsupported_target_kind"),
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

    def test_open_conversation_checks_chat_header_identity(self) -> None:
        """聊天头联系人冲突或缺失时拒绝；XML 会话 ID 不参与身份判断。"""

        cases = (
            (_chat_xml().replace('text="张三"', 'text="李四"'), "identity_mismatch"),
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

    def test_chat_header_prefers_title_container_over_embedded_job_card(self) -> None:
        """聊天头身份限定在 cl_title；职位卡同名字段不参与。"""

        xml = (
            '<hierarchy>'
            '<node resource-id="ll_card_view">'
            '<node resource-id="tv_title" text="职位卡标题"/>'
            '<node resource-id="tv_sub_title" text="职位卡公司"/></node>'
            '<node resource-id="cl_title">'
            '<node resource-id="tv_title" text="张三"/>'
            '<node resource-id="tv_sub_title" text="示例公司"/></node>'
            '</hierarchy>'
        )
        page = page_state(PageKind.CHAT)
        with ctx('b3-chat-header-container') as trace:
            actions = BossActions(_FakeDevice(trace, [xml]))
            messages._verify_chat_identity(
                actions, xml, ConversationRef(contact="张三", company="示例公司"),
                page, "op-1",
            )
            with self.assertRaises(BossActionError) as raised:
                messages._verify_chat_identity(
                    actions, xml,
                    ConversationRef(contact="职位卡标题", company="职位卡公司"),
                    page, "op-2",
                )
        self.assertEqual(raised.exception.reason, "identity_mismatch")

    def test_agency_chat_subtitle_ignores_client_company_from_job_card(self) -> None:
        """副标题为代理/猎头角色时，职位卡客户公司不参与会话身份；直接雇员仍回退。"""

        def chat(subtitle: str) -> str:
            """构造带代理角色副标题和职位卡客户公司的聊天头。"""

            return (
                '<hierarchy>'
                '<node resource-id="cl_title">'
                '<node resource-id="tv_title" text="张三"/>'
                f'<node resource-id="tv_sub_title" text="{subtitle}"/></node>'
                '<node resource-id="ll_card_view">'
                '<node resource-id="tv_company_name" text="客户公司"/></node>'
                '</hierarchy>'
            )

        page = page_state(PageKind.CHAT)
        with ctx('b3-agency-identity') as trace:
            actions = BossActions(_FakeDevice(trace, [chat("猎头顾问")]))
            # 列表公司是代理方；聊天头只有角色，职位卡是客户公司：按联系人通过。
            messages._verify_chat_identity(
                actions, chat("猎头顾问"),
                ConversationRef(contact="张三", company="代理公司"),
                page, "op-1", require_all=True,
            )
            with self.assertRaises(BossActionError) as direct:
                messages._verify_chat_identity(
                    actions, chat("HR"),
                    ConversationRef(contact="张三", company="代理公司"),
                    page, "op-2", require_all=True,
                )
            with self.assertRaises(BossActionError) as contact:
                messages._verify_chat_identity(
                    actions, chat("猎头顾问"),
                    ConversationRef(contact="李四", company="代理公司"),
                    page, "op-3", require_all=True,
                )
        self.assertEqual(direct.exception.reason, "identity_mismatch")
        self.assertEqual(contact.exception.reason, "identity_mismatch")

    def test_chat_identity_allows_missing_company_with_matching_contact(self) -> None:
        """真实聊天头只显示联系人时，require_all 不因公司缺失拒绝。"""

        xml = (
            '<hierarchy><node resource-id="cl_title">'
            '<node resource-id="tv_title" text="张三"/>'
            '</node></hierarchy>'
        )
        page = page_state(PageKind.CHAT)
        with ctx('b3-chat-company-absent') as trace:
            actions = BossActions(_FakeDevice(trace, [xml]))
            messages._verify_chat_identity(
                actions, xml,
                ConversationRef(contact="张三", company="示例公司"),
                page, "op-1", require_all=True,
            )

    def test_chat_identity_still_requires_contact_when_company_present(self) -> None:
        """公司可见但联系人缺失时仍按 require_all 拒绝。"""

        xml = (
            '<hierarchy><node resource-id="cl_title">'
            '<node resource-id="tv_sub_title" text="示例公司"/>'
            '</node></hierarchy>'
        )
        page = page_state(PageKind.CHAT)
        with ctx('b3-chat-contact-absent') as trace:
            actions = BossActions(_FakeDevice(trace, [xml]))
            with self.assertRaises(BossActionError) as raised:
                messages._verify_chat_identity(
                    actions, xml,
                    ConversationRef(contact="张三", company="示例公司"),
                    page, "op-1", require_all=True,
                )
        self.assertEqual(raised.exception.reason, "identity_unavailable")

    def test_open_conversation_uses_contact_company_and_ignores_job_and_xml_id(self) -> None:
        """会话身份只用联系人与公司，职位或 XML ID 变化不影响打开。"""

        listing_xml = (
            '<hierarchy><node resource-id="recyclerView" scrollable="true">'
            '<node clickable="true" bounds="[0,100][1000,300]" conversation-id="c-1">'
            '<node resource-id="tv_name" text="张三"/>'
            '<node resource-id="company" text="示例公司"/>'
            '<node resource-id="job" text="后端工程师"/>'
            '<node resource-id="tv_msg" text="你好"/>'
            '<node resource-id="tv_time_v2" text="10:20"/></node></node></hierarchy>'
        )

        def chat_xml(company: str) -> str:
            """构造带无关 XML ID、联系人与公司字段且职位不同的聊天页。"""

            return (
                '<hierarchy><node text="聊天"/>'
                '<node resource-id="chat_header_contact" conversation-id="ignored-id" text="张三"/>'
                f'<node resource-id="chat_header_company" text="{company}"/>'
                '<node resource-id="tv_position_name" text="另一个职位"/>'
                '<node resource-id="chat_input" class="android.widget.EditText"/>'
                '<node text="发送"/>'
                '<node resource-id="message_item" direction="inbound"><node text="你好"/></node>'
                '</hierarchy>'
            )

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-stable-id-field-fallback", log_dir=log_dir)
            actions = BossActions(_FakeDevice(trace, [listing_xml, chat_xml("示例公司")]))
            ref = actions.read_conversation_list(timeout_s=2.0).items[0].ref
            view = actions.open_conversation(ref, timeout_s=2.0)

            mismatch_trace = TraceContext.create("b3-stable-id-field-mismatch", log_dir=log_dir)
            mismatch_actions = BossActions(
                _FakeDevice(mismatch_trace, [listing_xml, chat_xml("完全不同企业")])
            )
            mismatch_ref = mismatch_actions.read_conversation_list(timeout_s=2.0).items[0].ref
            with self.assertRaises(BossActionError) as raised:
                mismatch_actions.open_conversation(mismatch_ref, timeout_s=2.0)

        self.assertEqual(view.ref, ref)
        self.assertEqual(ref.message_id, sha256("你好".encode()).hexdigest())
        self.assertEqual(raised.exception.reason, "identity_mismatch")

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
        with device_context(_FakeDevice, [listing_xml, chat_xml], name='b3-real-header') as (trace, device):
            actions = BossActions(device)
            ref = actions.read_conversation_list(timeout_s=2.0).items[0].ref
            view = actions.open_conversation(ref, timeout_s=2.0)

        self.assertEqual(view.read_scope, "current_viewport")

    def test_open_conversation_reuses_fresh_listing_without_reread(self) -> None:
        """传入新鲜 listing 时点击前不整页读取/截图，仅前台核对一次并点击一次。"""

        clock = _FakeClock()
        with device_context(_FakeDevice, [_messages_xml(), _chat_xml()], name='b3-open-reuse') as (trace, device):
            actions = BossActions(device)
            with patch.object(messages.time, "monotonic", clock.monotonic), \
                    patch.object(messages.time, "sleep", clock.sleep):
                listing = messages.read_conversation_list(
                    actions, deadline=1e12, operation_id="op-read",
                )
                dumps_after_list = device.dump_count
                shots_after_list = len([call for call in device.calls if call[0] == "screenshot"])
                view = messages.open_conversation(
                    actions, listing.items[0].ref,
                    deadline=1e12, operation_id="op-open", listing=listing,
                )
                total_dumps = device.dump_count
                total_shots = len([call for call in device.calls if call[0] == "screenshot"])
                foregrounds = [call for call in device.calls if call[0] == "foreground"]

        self.assertEqual(dumps_after_list, 1)
        # 仅点击后一次读页：若点击前又整页读取，总数会是 3。
        self.assertEqual(total_dumps, 2)
        # 复用不重复截图。
        self.assertEqual(total_shots, shots_after_list)
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)
        # 列表读取一次前台 + 复用核对一次前台 + 点击后读页一次前台。
        self.assertEqual(len(foregrounds), 3)
        self.assertEqual(view.read_scope, "current_viewport")

    def test_open_conversation_stale_listing_falls_back_to_full_read(self) -> None:
        """listing 的前台 Activity 已变化时回退完整读取，再点击一次。"""

        clock = _FakeClock()
        with device_context(_FakeDevice, [_messages_xml(), _chat_xml()], name='b3-open-stale') as (trace, device):
            actions = BossActions(device)
            with patch.object(messages.time, "monotonic", clock.monotonic), \
                    patch.object(messages.time, "sleep", clock.sleep):
                listing = messages.read_conversation_list(
                    actions, deadline=1e12, operation_id="op-read",
                )
                dumps_after_list = device.dump_count
                device.activity = ".OtherActivity"
                view = messages.open_conversation(
                    actions, listing.items[0].ref,
                    deadline=1e12, operation_id="op-open", listing=listing,
                )
                total_dumps = device.dump_count

        self.assertEqual(dumps_after_list, 1)
        # 列表读取 1 次 + 回退完整读取 1 次 + 点击后读页 1 次 = 3。
        self.assertEqual(total_dumps, 3)
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)
        self.assertEqual(view.read_scope, "current_viewport")

    def test_open_conversation_bounded_post_click_reads(self) -> None:
        """每次点击后最多读两次：确认 CHAT 后停止；仍在列表时只补点一次。"""

        cases = (
            ("chat_first", [_messages_xml(), _chat_xml()], "chat", 1, [1.0], 1),
            ("messages_then_chat", [_messages_xml(), _messages_xml(), _chat_xml()], "chat", 2, [1.0, 1.5], 1),
            ("messages_twice", [_messages_xml()] * 6,
             "navigation_not_confirmed", 5, [1.0, 1.5, 1.0, 1.5], 2),
        )
        with tempfile.TemporaryDirectory() as log_dir:
            for index, (name, dumps, outcome, expected_reads, expected_sleeps, expected_taps) in enumerate(cases):
                with self.subTest(case=name):
                    clock = _FakeClock()
                    trace = TraceContext.create(f"b3-open-bounded-{index}", log_dir=log_dir)
                    device = _FakeDevice(trace, [dumps[0]])
                    device.dump_snapshots = dumps
                    actions = BossActions(device)
                    with patch.object(messages.time, "monotonic", clock.monotonic), \
                            patch.object(messages.time, "sleep", clock.sleep):
                        listing = messages.read_conversation_list(
                            actions, deadline=1e12, operation_id="op-read",
                        )
                        dumps_after_list = device.dump_count
                        if outcome == "chat":
                            view = messages.open_conversation(
                                actions, listing.items[0].ref,
                                deadline=1e12, operation_id="op-open", listing=listing,
                            )
                            self.assertEqual(view.read_scope, "current_viewport")
                        else:
                            with self.assertRaises(BossActionError) as raised:
                                messages.open_conversation(
                                    actions, listing.items[0].ref,
                                    deadline=1e12, operation_id="op-open", listing=listing,
                                )
                            self.assertEqual(raised.exception.reason, outcome)
                            self.assertTrue(raised.exception.effect_may_have_occurred)
                        post_click_reads = device.dump_count - dumps_after_list
                    self.assertEqual(post_click_reads, expected_reads)
                    self.assertEqual(clock.sleeps, expected_sleeps)
                    self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), expected_taps)

    def test_open_conversation_retries_once_after_dropped_click(self) -> None:
        """原列表连续读到两次后刷新身份，第二次点击进入 CHAT 并核验身份。"""

        dumps = [
            _messages_xml(), _messages_xml(), _messages_xml(), _messages_xml(),
            _messages_xml(), _chat_xml(),
        ]
        with device_context(_FakeDevice, [dumps[0]], name='b3-open-retry-success') as (trace, device):
            device.dump_snapshots = dumps
            actions = BossActions(device)
            clock = _FakeClock()
            with patch.object(messages.time, "monotonic", clock.monotonic), \
                    patch.object(messages.time, "sleep", clock.sleep):
                listing = actions.read_conversation_list(timeout_s=20.0)
                result = messages.open_conversation(
                    actions, listing.items[0].ref, deadline=1e12,
                    operation_id="op-open", listing=listing,
                )

        self.assertEqual(result.read_scope, "current_viewport")
        self.assertEqual(result.ref.contact, "张三")
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)
        self.assertEqual(device.dump_count, 6)
        self.assertEqual(clock.sleeps, [1.0, 1.5, 1.0, 1.5])

    def test_open_conversation_retries_at_most_once(self) -> None:
        """两次点击都未打开时返回 navigation_not_confirmed，绝不发出第三次点击。"""

        with device_context(_FakeDevice, [_messages_xml()], name='b3-open-retry-fail') as (trace, device):
            device.dump_snapshots = [_messages_xml()] * 6
            actions = BossActions(device)
            clock = _FakeClock()
            with patch.object(messages.time, "monotonic", clock.monotonic), \
                    patch.object(messages.time, "sleep", clock.sleep):
                listing = actions.read_conversation_list(timeout_s=20.0)
                with self.assertRaises(BossActionError) as raised:
                    messages.open_conversation(
                        actions, listing.items[0].ref, deadline=1e12,
                        operation_id="op-open", listing=listing,
                    )

        self.assertEqual(raised.exception.reason, "navigation_not_confirmed")
        self.assertTrue(raised.exception.effect_may_have_occurred)
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)
        self.assertEqual(device.dump_count, 6)
        self.assertEqual(clock.sleeps, [1.0, 1.5, 1.0, 1.5])

    def test_open_conversation_does_not_retry_when_dialog_appears(self) -> None:
        """第一次点击后的页面为弹窗时保留既有错误且只点击一次。"""

        dialog = '<hierarchy><node resource-id="dialog" text="确认操作"/></hierarchy>'
        with device_context(_FakeDevice, [_messages_xml()], name='b3-open-retry-dialog') as (trace, device):
            device.dump_snapshots = [_messages_xml(), dialog]
            actions = BossActions(device)
            clock = _FakeClock()
            with patch.object(messages.time, "monotonic", clock.monotonic), \
                    patch.object(messages.time, "sleep", clock.sleep):
                listing = actions.read_conversation_list(timeout_s=20.0)
                with self.assertRaises(BossActionError) as raised:
                    messages.open_conversation(
                        actions, listing.items[0].ref, deadline=1e12,
                        operation_id="op-open", listing=listing,
                    )

        self.assertEqual(raised.exception.reason, "navigation_not_confirmed")
        self.assertEqual(raised.exception.page.kind, PageKind.DIALOG)
        self.assertTrue(raised.exception.effect_may_have_occurred)
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)
        self.assertEqual(device.dump_count, 2)

    def test_open_conversation_retry_requires_unique_fresh_target(self) -> None:
        """重试前最新列表中的目标歧义或缺失时返回原定位错误，不补点。"""

        cases = (
            ("ambiguous", _messages_xml(duplicate=True), "target_ambiguous"),
            ("missing", _conversation_list_xml(("李四",)), "target_unavailable"),
        )
        with tempfile.TemporaryDirectory() as log_dir:
            for index, (name, refreshed, expected_reason) in enumerate(cases):
                with self.subTest(case=name):
                    trace = TraceContext.create(f"b3-open-retry-target-{index}", log_dir=log_dir)
                    device = _FakeDevice(trace, [_messages_xml()])
                    device.dump_snapshots = [
                        _messages_xml(), _messages_xml(), _messages_xml(), refreshed,
                    ]
                    actions = BossActions(device)
                    clock = _FakeClock()
                    with patch.object(messages.time, "monotonic", clock.monotonic), \
                            patch.object(messages.time, "sleep", clock.sleep):
                        listing = actions.read_conversation_list(timeout_s=20.0)
                        with self.assertRaises(BossActionError) as raised:
                            messages.open_conversation(
                                actions, listing.items[0].ref, deadline=1e12,
                                operation_id="op-open", listing=listing,
                            )

                    self.assertEqual(raised.exception.reason, expected_reason)
                    self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)
                    self.assertEqual(device.dump_count, 4)


if __name__ == "__main__":
    unittest.main()
