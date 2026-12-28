"""验证 B3 会话列表解析、行分类、未读证据与页边界语义。"""

from __future__ import annotations

import json
import tempfile
import unittest

from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from actions.boss import (
    BossActions,
    ConversationRef,
    JobRef,
    ListPage,
    PageKind,
    PageState,
    jobs,
    messages,
)
from actions.device.interface import DeviceError
from actions.device.trace import TraceContext
from tests.support.factories import (
    ctx,
    device_context,
)
from tests.replay.conversation_fixtures import (
    CORPUS_ROOT,
    catalog_frames,
    frame_xml,
)

from tests.test_boss_messages.helpers import (
    _REPLAY_MESSAGE_FRAME_ID,
    _messages_xml,
    _unread_filter_mixed_list_xml,
    _borderless_row_list_xml,
    _FakeDevice,
    _actions,
)


class BossMessagesConversationListTests(unittest.TestCase):
    """覆盖 read_conversation_list/parse_conversation_list 的解析、证据、边界与统一 facade。"""

    def test_list_keeps_system_row_and_unknown_unread(self) -> None:
        """系统通知独立分类，缺少角标的行不因筛选模式变成已读或未读。"""

        with device_context(_FakeDevice, [_messages_xml(selected="未读")], name='b3-list') as (trace, device):
            result = messages.read_conversation_list(_actions(device), deadline=1e12, operation_id="op-1")

        self.assertEqual(result.filter_mode, messages.ConversationFilterMode.ALL.value)
        self.assertEqual(len(result.items), 2)
        self.assertEqual(result.items[0].unread, True)
        self.assertEqual(result.items[0].unread_evidence, "visible_badge_count")
        self.assertIn("explicit_contact_field", result.items[0].kind_evidence)
        self.assertIn("preview_message_hash", result.items[0].row_evidence)
        self.assertEqual(result.items[0].preview, "你好，最近怎么样")
        self.assertEqual(result.items[0].ref.message_id, sha256("你好，最近怎么样".encode()).hexdigest())
        self.assertFalse(hasattr(result.items[0].ref, "stable_id"))
        self.assertIn("visible_bounds", result.items[0].row_evidence)
        self.assertEqual(result.items[1].kind, messages.ConversationKind.SYSTEM)
        self.assertIsNone(result.items[1].unread)
        self.assertEqual(result.items[1].unread_evidence, "badge_subcontrol_unavailable")

        weekday_xml = _messages_xml().replace('text="10:20"', 'text="星期一"')
        with device_context(_FakeDevice, [weekday_xml], name='b3-list-weekday') as (trace, device):
            weekday = messages.read_conversation_list(
                _actions(device), deadline=1e12, operation_id="op-2",
            )
        self.assertEqual(weekday.items[0].timestamp_text, "星期一")
        self.assertIn("visible_system_marker", result.items[1].kind_evidence)

        # 预览正文里的日期形状不能被当作会话时间；只读取已校准的 tv_time_v2。
        preview_date_xml = _messages_xml().replace(
            'text="你好，最近怎么样"', 'text="约你11月29日面试"', 1,
        )
        with device_context(_FakeDevice, [preview_date_xml], name='b3-list-preview-date') as (trace, device):
            preview_date = messages.read_conversation_list(
                _actions(device), deadline=1e12, operation_id="op-3",
            )
        self.assertEqual(preview_date.items[0].timestamp_text, "10:20")
        self.assertEqual(preview_date.items[0].preview, "约你11月29日面试")

    def test_hr_preview_system_words_do_not_downgrade_row_to_system(self) -> None:
        """HR 预览正文出现 System design 等词时仍按明确 HR 结构字段分类。"""

        listing = messages.parse_conversation_list(
            PageState(PageKind.MESSAGES), _unread_filter_mixed_list_xml(),
            filter_source="unread",
        )

        self.assertEqual(len(listing.items), 2)
        card, hr = listing.items
        self.assertEqual(card.kind, messages.ConversationKind.SYSTEM)
        self.assertIn("visible_system_marker", card.kind_evidence)
        self.assertIsNone(card.ref.company)
        self.assertIsNone(card.ref.job)
        self.assertEqual(hr.kind, messages.ConversationKind.HR)
        self.assertTrue(hr.unread)
        self.assertEqual(hr.unread_count, 1)
        self.assertEqual(hr.unread_evidence, "visible_badge_count")
        self.assertEqual(hr.ref.contact, "合成联系人")
        self.assertEqual(hr.ref.company, "合成环球服务中心")
        self.assertEqual(hr.ref.job, "Java")
        self.assertEqual(hr.timestamp_text, "星期三")
        self.assertEqual(hr.filter_source, "unread")
        self.assertIn("System design", hr.preview)
        self.assertIn("explicit_company_field", hr.kind_evidence)
        self.assertIn("explicit_job_field", hr.kind_evidence)
        self.assertNotIn("visible_system_marker", hr.kind_evidence)

    def test_preview_markers_keep_hr_and_true_system_cards_skip(self) -> None:
        """各类系统词只在预览中出现不改判 HR；显式 system 类型与真实系统卡片仍跳过。"""

        for preview in (
            "System design 面试", "关于新职位沟通", "系统通知测试", "new job question",
            "system 消息",
        ):
            with self.subTest(preview=preview):
                listing = messages.parse_conversation_list(
                    PageState(PageKind.MESSAGES),
                    _unread_filter_mixed_list_xml(preview=preview),
                    filter_source="unread",
                )
                self.assertEqual(listing.items[1].kind, messages.ConversationKind.HR)
                self.assertTrue(listing.items[1].unread)

        explicit = messages.parse_conversation_list(
            PageState(PageKind.MESSAGES),
            _unread_filter_mixed_list_xml(hr_extra_attrs=' kind="system"'),
            filter_source="unread",
        )
        self.assertEqual(explicit.items[1].kind, messages.ConversationKind.SYSTEM)
        self.assertIn("explicit_system_type", explicit.items[1].kind_evidence)

        boundary_xml = (
            '<hierarchy bounds="[0,0][1080,2400]">'
            '<node resource-id="tv_filter" text="筛选" clickable="true" '
            'bounds="[859,383][1025,457]"/>'
            '<node class="androidx.recyclerview.widget.RecyclerView" resource-id="recyclerView" '
            'scrollable="true" bounds="[0,489][1080,2218]">'
            '<node class="android.view.ViewGroup" resource-id="conversation_row" clickable="true" '
            'bounds="[0,489][1080,700]">'
            '<node resource-id="tv_name" text="Ecosystem 动态"/>'
            '<node resource-id="tv_msg" text="有一条更新"/>'
            '<node resource-id="tv_time_v2" text="10:20"/>'
            '</node></node></hierarchy>'
        )
        boundary = messages.parse_conversation_list(
            PageState(PageKind.MESSAGES), boundary_xml,
        )
        self.assertEqual(boundary.items[0].kind, messages.ConversationKind.UNKNOWN)
        self.assertNotIn("visible_system_marker", boundary.items[0].kind_evidence)

    def test_conversation_unread_evidence_preserves_yes_no_unknown(self) -> None:
        """只按明确 XML 角标判断未读或已读，缺少可见标记时保持 unknown。"""

        no_badge = _messages_xml().replace(
            '<node class="android.widget.TextView" resource-id="unread_badge" text="2" '
            'bounds="[149,522][193,566]"/>',
            '',
            1,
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

    def test_duplicate_identity_is_ambiguous_without_collapsing_rows(self) -> None:
        """重复可见联系人保留两行并标记歧义，不能只按文本点击。"""

        with device_context(_FakeDevice, [_messages_xml(duplicate=True)], name='b3-duplicate') as (trace, device):
            result = messages.read_conversation_list(_actions(device), deadline=1e12, operation_id="op-2")

        self.assertEqual(len(result.items), 3)
        self.assertTrue(result.items[0].ref.identity_ambiguous)
        self.assertTrue(result.items[2].ref.identity_ambiguous)

    def test_offscreen_boundary_footer_does_not_prove_list_bottom(self) -> None:
        """列表视口外的页脚不证明已经滚到底部；视口内的明确边界才算。"""

        offscreen = _messages_xml().replace(
            "</hierarchy>",
            '<node resource-id="tv_foot" text="以上是30天内的联系人" '
            'bounds="[0,2300][1080,2360]"/></hierarchy>',
            1,
        )
        visible = offscreen.replace(
            'bounds="[0,2300][1080,2360]"', 'bounds="[0,2100][1080,2180]"',
        )
        with tempfile.TemporaryDirectory() as log_dir:
            for index, (xml, expected) in enumerate(((offscreen, None), (visible, True))):
                with self.subTest(index=index):
                    result = BossActions(
                        _FakeDevice(TraceContext.create(f"b3-boundary-{index}", log_dir=log_dir), [xml])
                    ).read_conversation_list(timeout_s=2.0)
                    self.assertEqual(result.bottom_reached, expected)

    def test_clickable_toolbar_is_not_a_conversation_row(self) -> None:
        """RecyclerView 外同名资源或可点击控件不会混入会话行。"""

        xml = _messages_xml().replace(
            '<node class="androidx.recyclerview.widget.RecyclerView"',
            '<node resource-id="toolbar" clickable="true" bounds="[0,232][1080,489]">'
            '<node resource-id="tv_name" text="工具栏"/></node>'
            '<node class="androidx.recyclerview.widget.RecyclerView"',
            1,
        )
        with ctx('b3-outside-row') as trace:
            result = _actions(_FakeDevice(trace, [xml])).read_conversation_list(timeout_s=2.0)

        self.assertEqual(len(result.items), 2)
        self.assertNotEqual(result.items[0].ref.contact, "工具栏")

    def test_full_width_row_bounds_unchanged_and_clipped_row_incomplete(self) -> None:
        """真实完整行保留原 bounds；合成裁切行仍验证视口边界状态。"""

        frames = [
            frame for _, frame in catalog_frames(self)
            if frame["frame_id"] == _REPLAY_MESSAGE_FRAME_ID
            and frame["page_type"] == "messages"
            and frame["pair_status"] == "paired"
        ]
        self.assertEqual(len(frames), 1, "fixture=3eaf8c63d3422913 category=messages reason=fixture_missing")
        frame = frames[0]
        replayed = messages.parse_conversation_list(
            PageState(PageKind.MESSAGES),
            frame_xml(frame),
            screenshot=(CORPUS_ROOT / frame["files"]["png"]).read_bytes(),
        )
        with ctx('b3-row-full') as trace:
            clipped = _actions(_FakeDevice(trace, [
                _borderless_row_list_xml(viewport_bounds="[0,900][1080,1050]"),
            ])).read_conversation_list(timeout_s=2.0)

        self.assertEqual(replayed.items[0].bounds, (0, 423, 1080, 633))
        self.assertIn("visible_bounds", replayed.items[0].row_evidence)
        self.assertNotIn("row_incomplete_or_clipped", replayed.items[0].row_evidence)
        self.assertEqual(clipped.items[0].bounds, (0, 955, 1080, 1066))
        self.assertEqual(clipped.items[0].unread_evidence, "row_incomplete_or_clipped")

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
            (messages, "open_conversation", lambda actions: actions.open_conversation(ConversationRef(contact="张三", company="示例公司"), timeout_s=2.0)),
            (messages, "read_conversation", lambda actions: actions.read_conversation(timeout_s=2.0)),
            (messages, "scroll_conversation", lambda actions: actions.scroll_conversation("down", timeout_s=2.0)),
        )
        with device_context(_FakeDevice, [_messages_xml()], name='b1-b3-facade') as (trace, device):
            actions = BossActions(device)
            called: list[tuple[str, str]] = []
            patches = []
            for module, name, _ in methods:
                def invoke(owner, *args, deadline, operation_id, expected_ref=None, before=None, swipe_count=1, swipe_fraction=None, swipe_duration_ms=None, include_screenshot=True, listing=None, _name=name):
                    """记录薄 facade 传递的绑定对象、总截止时间和操作 ID。"""

                    self.assertIs(owner, actions)
                    self.assertIsNone(expected_ref)
                    self.assertIsNone(before)
                    self.assertIsNone(listing)
                    self.assertTrue(include_screenshot)
                    if _name == "scroll_conversations":
                        self.assertEqual(swipe_count, 1)
                        self.assertIsNone(swipe_fraction)
                    if _name == "scroll_conversation":
                        self.assertIsNone(swipe_fraction)
                        self.assertIsNone(swipe_duration_ms)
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

    def test_filter_state_and_hidden_badge_keep_unknown_evidence(self) -> None:
        """checkable 不等于 selected，隐藏角标不能被当作未读或已读证据。"""

        checkable_xml = _messages_xml(hidden_badge=True).replace(
            ' selected="true"', ' checkable="true"'
        ).replace('text="全部"', 'text="全部" content-desc="unselected"')
        cases = (
            (checkable_xml, "all", None),
            (_messages_xml(selected="未读", hidden_badge=True), "all", None),
        )
        with tempfile.TemporaryDirectory() as log_dir:
            for index, (xml, expected_filter, expected_unread) in enumerate(cases):
                with self.subTest(index=index):
                    trace = TraceContext.create(f"b3-unknown-evidence-{index}", log_dir=log_dir)
                    result = BossActions(_FakeDevice(trace, [xml])).read_conversation_list(timeout_s=2.0)
                    self.assertEqual(result.filter_mode, expected_filter)
                    self.assertEqual(result.filter_source, "unfiltered")
                    self.assertEqual(result.items[0].unread, expected_unread)
                    self.assertNotEqual(result.items[0].preview, "2")

    def test_unclassified_conversation_row_remains_unknown(self) -> None:
        """通用姓名显示可以读取，但缺 HR 或系统类型证据时仍保持 unknown。"""

        xml = (
            '<hierarchy bounds="[0,0][1080,2400]"><node text="全部"/><node text="未读"/><node text="已读"/>'
            '<node resource-id="tv_filter" text="筛选"/>'
            '<node class="androidx.recyclerview.widget.RecyclerView" resource-id="recyclerView" '
            'bounds="[0,489][1080,2218]">'
            '<node resource-id="conversation_row" clickable="true" bounds="[0,100][1000,300]">'
            '<node resource-id="tv_name" text="未知通知"/><node resource-id="tv_msg" text="有一条更新"/>'
            '<node resource-id="tv_time_v2" text="09:00"/>'
            '</node></node></hierarchy>'
        )
        with ctx('b3-unclassified-row') as trace:
            result = BossActions(_FakeDevice(trace, [xml])).read_conversation_list(timeout_s=2.0)

        self.assertEqual(len(result.items), 1)
        self.assertEqual(result.items[0].kind, messages.ConversationKind.UNKNOWN)
        self.assertEqual(result.items[0].ref.contact, "未知通知")

    def test_row_text_does_not_become_list_boundary_evidence(self) -> None:
        """会话预览/行内搜索框与离屏或输入态搜索框不误证列表边界，顶部可见搜索框可证顶部。"""

        xml = _messages_xml().replace('你好，最近怎么样', '没有更多')
        with ctx('b3-row-boundary-text') as trace:
            result = BossActions(_FakeDevice(trace, [xml])).read_conversation_list(timeout_s=2.0)

        self.assertIsNone(result.top_evidence)
        self.assertIsNone(result.bottom_evidence)

        page = PageState(PageKind.MESSAGES)
        search_xml = _messages_xml(search_box=True)
        visible = messages.parse_conversation_list(page, search_xml)
        self.assertEqual(visible.top_evidence, "top_visible")
        self.assertIs(visible.top_reached, True)

        hidden = messages.parse_conversation_list(page, _messages_xml(search_box=True, search_visible=False))
        self.assertNotEqual(hidden.top_evidence, "top_visible")
        self.assertIsNone(hidden.top_reached)

        scrolled = messages.parse_conversation_list(
            page, _messages_xml(search_box=False).replace('text="张三"', 'text="李四"', 1),
        )
        self.assertNotEqual(scrolled.top_evidence, "top_visible")
        self.assertIsNone(scrolled.top_reached)

        offscreen = messages.parse_conversation_list(
            page, search_xml.replace('[132,265][1025,351]', '[132,600][1025,700]'),
        )
        self.assertNotEqual(offscreen.top_evidence, "top_visible")
        self.assertIsNone(offscreen.top_reached)

        in_row = messages.parse_conversation_list(
            page,
            _messages_xml().replace(
                '<node resource-id="tv_name" text="张三"',
                '<node class="android.widget.EditText" resource-id="com.hpbr.bosszhipin:id/et_input" '
                'text="搜索联系人、公司、聊天记录" bounds="[132,265][1025,351]"/>'
                '<node resource-id="tv_name" text="张三"',
                1,
            ),
        )
        self.assertNotEqual(in_row.top_evidence, "top_visible")
        self.assertIsNone(in_row.top_reached)

        focused = messages.parse_conversation_list(
            page, search_xml.replace('bounds="[132,265][1025,351]"',
                                     'focused="true" bounds="[132,265][1025,351]"'),
        )
        self.assertEqual(focused.top_evidence, "top_visible")
        self.assertIs(focused.top_reached, True)

        typed = messages.parse_conversation_list(
            page, search_xml.replace('text="搜索联系人、公司、聊天记录"', 'text="张三"'),
        )
        self.assertNotEqual(typed.top_evidence, "top_visible")
        self.assertIsNone(typed.top_reached)

        not_messages = messages.parse_conversation_list(PageState(PageKind.CHAT), search_xml)
        self.assertNotEqual(not_messages.top_evidence, "top_visible")
        self.assertIsNone(not_messages.top_reached)

    def test_list_page_carries_ui_xml_and_screenshot_evidence(self) -> None:
        """列表读取保留原始 XML 与成功配对的截图；截图失败或尺寸不符时不附带截图。"""

        xml = _messages_xml()
        with device_context(_FakeDevice, [xml], name='b3-evidence') as (trace, device):
            result = messages.read_conversation_list(
                _actions(device), deadline=1e12, operation_id="op-1",
            )
        self.assertEqual(result.ui_xml, xml)
        self.assertEqual(result.screenshot, device.screenshot_bytes)

        # 截图读取失败：保留 XML，但不携带截图。
        with device_context(_FakeDevice, [xml], name='b3-evidence-no-shot') as (trace, failed):
            failed.screenshot_error = DeviceError(operation="screenshot", reason="read_failed")
            no_shot = messages.read_conversation_list(
                _actions(failed), deadline=1e12, operation_id="op-2",
            )
        self.assertEqual(no_shot.ui_xml, xml)
        self.assertIsNone(no_shot.screenshot)

        # 截图与 XML 根尺寸不匹配：同样不携带截图，避免把错配画面当证据复用。
        mismatched_xml = xml.replace('[0,0][1080,2400]', '[0,0][1000,2000]', 1)
        with ctx('b3-evidence-mismatch') as trace:
            mismatched = messages.read_conversation_list(
                _actions(_FakeDevice(trace, [mismatched_xml])),
                deadline=1e12, operation_id="op-3",
            )
        self.assertIsNone(mismatched.screenshot)

        # 滚动读取同样携带最终视口的 XML 与截图证据。
        changed = _messages_xml().replace('text="张三"', 'text="李四"', 1)
        with device_context(_FakeDevice, [_messages_xml(), changed], name='b3-evidence-scroll') as (trace, scroll_device):
            scrolled = messages.scroll_conversations(
                _actions(scroll_device), "down", deadline=1e12, operation_id="op-4",
            )
        self.assertEqual(scrolled.ui_xml, changed)
        self.assertEqual(scrolled.screenshot, scroll_device.screenshot_bytes)

    def test_parse_conversation_list_matches_direct_read_without_device_access(self) -> None:
        """真实消息列表帧的纯解析与直接读取一致，且解析复用不访问设备。"""

        frames = [
            frame for _, frame in catalog_frames(self)
            if frame["frame_id"] == _REPLAY_MESSAGE_FRAME_ID
            and frame["page_type"] == "messages"
            and frame["pair_status"] == "paired"
            and frame["foreground"] is not None
        ]
        self.assertTrue(frames, "fixture=none category=messages reason=no_paired_frame")
        frame = frames[0]
        xml = frame_xml(frame)
        foreground = frame["foreground"]
        page = PageState(
            kind=PageKind.MESSAGES,
            package=foreground["package"],
            activity=foreground["activity"],
        )
        with device_context(_FakeDevice, [xml], name='b3-parse-direct') as (trace, device):
            direct = messages.read_conversation_list(
                _actions(device), deadline=1e12, operation_id="op-direct",
            )
        parsed = messages.parse_conversation_list(
            page, xml, screenshot=device.screenshot_bytes,
            filter_source=direct.filter_source,
        )
        self.assertEqual(parsed.items, direct.items)
        self.assertEqual(
            tuple(item.ref for item in parsed.items),
            tuple(item.ref for item in direct.items),
        )
        self.assertEqual(parsed.filter_active, direct.filter_active)
        self.assertEqual(parsed.filter_source, direct.filter_source)
        self.assertEqual(parsed.viewport_id, direct.viewport_id)
        self.assertEqual(parsed.ui_xml, xml)
        self.assertEqual(parsed.screenshot, device.screenshot_bytes)

        with self.assertRaises(ValueError):
            messages.parse_conversation_list("not-a-page", xml)
        with self.assertRaises(ValueError):
            messages.parse_conversation_list(page, "   ")


if __name__ == "__main__":
    unittest.main()
