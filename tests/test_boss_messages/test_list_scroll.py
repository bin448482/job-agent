"""验证 B3 会话列表滚动、手势参数与滚动进展证据。"""

from __future__ import annotations

import tempfile
import unittest

from actions.boss import (
    BossActions,
    PageKind,
    PageState,
    messages,
)
from actions.device.trace import TraceContext
from tests.support.factories import device_context

from tests.test_boss_messages.helpers import (
    _messages_xml,
    _FakeDevice,
    _actions,
)


class BossMessagesListScrollTests(unittest.TestCase):
    """覆盖 scroll_conversations 的进展、边界、参数校验、before 复用与滚动结果。"""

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

    def test_short_list_without_filter_control_scroll_reports_unchanged_with_footer(self) -> None:
        """短列表无筛选控件时滚动无变化仍保留 filter_control_absent、页脚边界与相同视口。"""

        short_list = _messages_xml().replace(
            '<node resource-id="tv_filter" text="筛选" clickable="true" '
            'bounds="[859,383][1025,457]"/>',
            "",
            1,
        ).replace(
            "</hierarchy>",
            '<node resource-id="tv_foot" text="以上是30天内的联系人" '
            'bounds="[0,2100][1080,2180]"/></hierarchy>',
            1,
        )
        before = messages._list_page(PageState(PageKind.MESSAGES), short_list)
        self.assertIn("filter_control_absent", before.status_evidence)
        self.assertIs(before.bottom_reached, True)
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-short-list-scroll", log_dir=log_dir)
            result = BossActions(_FakeDevice(trace, [short_list, short_list])).scroll_conversations(
                "up", timeout_s=2.0,
            )
        self.assertFalse(result.changed)
        self.assertEqual(result.viewport_id, before.viewport_id)
        self.assertIs(result.bottom_reached, True)
        self.assertIn("filter_control_absent", result.status_evidence)
        self.assertIs(result.filter_active, False)
        self.assertEqual(result.filter_source, "unfiltered")
        self.assertIn("scroll_no_content_change", result.status_evidence)

        # 顶部可见搜索框作为顶部证据；滚离顶部后搜索框消失，不能继续报 top_reached=True。
        search_node = (
            '<node class="android.widget.EditText" resource-id="com.hpbr.bosszhipin:id/et_input" '
            'text="搜索联系人、公司、聊天记录" bounds="[132,265][1025,351]"/>'
        )
        top_list = short_list.replace('<node resource-id="tab_container">',
                                      search_node + '<node resource-id="tab_container">', 1)
        top_before = messages._list_page(PageState(PageKind.MESSAGES), top_list)
        self.assertEqual(top_before.top_evidence, "top_visible")
        self.assertIs(top_before.top_reached, True)
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-short-list-top-search", log_dir=log_dir)
            top_unchanged = BossActions(_FakeDevice(trace, [top_list, top_list])).scroll_conversations(
                "up", timeout_s=2.0, before=top_before,
            )
        self.assertFalse(top_unchanged.changed)
        self.assertEqual(top_unchanged.top_evidence, "top_visible")
        self.assertIs(top_unchanged.top_reached, True)

        scrolled_away = top_list.replace(search_node, "", 1).replace('text="张三"', 'text="李四"', 1)
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-scroll-away-top", log_dir=log_dir)
            left_top = BossActions(_FakeDevice(trace, [scrolled_away])).scroll_conversations(
                "down", timeout_s=2.0, before=top_before,
            )
        self.assertTrue(left_top.changed)
        self.assertIsNone(left_top.top_evidence)
        self.assertIsNone(left_top.top_reached)

    def test_scroll_preserves_current_or_existing_filter_source(self) -> None:
        """已知 read 来源沿用 read；未知来源保持 existing_filter，不伪造已读。"""
        for known_source, expected in (("read", "read"), (None, "existing_filter")):
            with self.subTest(source=known_source), device_context(_FakeDevice, [
                    _messages_xml(filter_active=True), _messages_xml(filter_active=True),
                ], name="b3-scroll-filter") as (trace, device):
                actions = BossActions(device)
                if known_source is not None:
                    actions._conversation_filter_source = known_source
                result = actions.scroll_conversations("down", timeout_s=2.0)
                self.assertEqual(result.filter_source, expected)
                self.assertTrue(result.filter_active)
                self.assertEqual(result.items[0].filter_source, expected)

    def test_scroll_reuses_provided_before_without_rereading(self) -> None:
        """传入 before 时滚动前零快照读取，changed/overlap/filter_source 与重新读取一致。"""

        first = _messages_xml(filter_active=True)
        second = first.replace('text="张三"', 'text="李四"', 1)
        before = messages._list_page(
            PageState(PageKind.MESSAGES), first, filter_source="read",
        )

        with tempfile.TemporaryDirectory() as log_dir:
            baseline_trace = TraceContext.create("b3-scroll-baseline", log_dir=log_dir)
            baseline_device = _FakeDevice(baseline_trace, [first, second])
            baseline_actions = _actions(baseline_device)
            baseline_actions._conversation_filter_source = "read"
            baseline = baseline_actions.scroll_conversations("down", timeout_s=2.0)
            baseline_shots = [call for call in baseline_device.calls if call[0] == "screenshot"]

            reuse_trace = TraceContext.create("b3-scroll-reuse", log_dir=log_dir)
            reuse_device = _FakeDevice(reuse_trace, [first, second])
            reuse = _actions(reuse_device).scroll_conversations(
                "down", timeout_s=2.0, before=before,
            )
            reuse_shots = [call for call in reuse_device.calls if call[0] == "screenshot"]

        # 未传 before：读滚动前快照再加滚动后快照，共 2 次截图；传 before：只读滚动后 1 次。
        self.assertEqual(len(baseline_shots), 2)
        self.assertEqual(len(reuse_shots), 1)
        self.assertTrue(reuse.changed)
        self.assertEqual(reuse.changed, baseline.changed)
        self.assertEqual(reuse.overlap_refs, baseline.overlap_refs)
        self.assertEqual(reuse.filter_source, "read")
        self.assertEqual(reuse.filter_source, baseline.filter_source)
        self.assertTrue(reuse.filter_active)

    def test_scroll_swipe_count_repeats_gestures_and_reads_final_viewport_once(self) -> None:
        """批量手势连续执行 swipe_count 次，中间不读取，只读一个最终视口。"""

        first = _messages_xml()
        snapshots = [
            first,
            first.replace('text="张三"', 'text="李四"', 1),
            first.replace('text="张三"', 'text="王五"', 1),
            first.replace('text="张三"', 'text="赵六"', 1),
        ]
        before = messages._list_page(PageState(PageKind.MESSAGES), first)

        with device_context(_FakeDevice, snapshots, name='b3-scroll-batch') as (trace, device):
            result = _actions(device).scroll_conversations(
                "up", timeout_s=2.0, before=before, swipe_count=3,
            )

        swipes = [call for call in device.calls if call[0] == "swipe"]
        shots = [call for call in device.calls if call[0] == "screenshot"]
        self.assertEqual(len(swipes), 3)
        self.assertEqual(len(shots), 1)
        self.assertTrue(result.changed)
        self.assertEqual(result.items[0].ref.contact, "赵六")

    def test_scroll_rejects_unbounded_swipe_count_before_any_gesture(self) -> None:
        """swipe_count 只接受 1 到 4 的整数，非法值在任何手势前被拒绝。"""

        with device_context(_FakeDevice, [_messages_xml()], name='b3-scroll-batch-invalid') as (trace, device):
            actions = _actions(device)
            for value in (0, 5, True, 1.5, "2", None):
                with self.subTest(swipe_count=value):
                    with self.assertRaises(ValueError):
                        actions.scroll_conversations("up", timeout_s=2.0, swipe_count=value)

        self.assertEqual([call for call in device.calls if call[0] == "swipe"], [])

    def test_scroll_small_swipe_fraction_centers_and_shortens_gesture(self) -> None:
        """swipe_fraction 以屏幕中心对称缩短手势跨度；默认仍保留既有 25%–75%。"""

        first = _messages_xml()
        second = first.replace('text="张三"', 'text="李四"', 1)
        before = messages._list_page(PageState(PageKind.MESSAGES), first)
        with device_context(_FakeDevice, [second], name='b3-scroll-fraction') as (trace, device):
            result = _actions(device).scroll_conversations(
                "up", timeout_s=2.0, before=before, swipe_fraction=0.25,
            )
        swipe = next(call for call in device.calls if call[0] == "swipe")
        self.assertEqual(swipe[1], 540)
        self.assertEqual(swipe[2], 900)
        self.assertEqual(swipe[3], 540)
        self.assertEqual(swipe[4], 1500)
        self.assertTrue(result.changed)

        with device_context(_FakeDevice, [second], name='b3-scroll-default-fraction') as (trace, device):
            _actions(device).scroll_conversations("up", timeout_s=2.0, before=before)
        default_swipe = next(call for call in device.calls if call[0] == "swipe")
        self.assertEqual((default_swipe[2], default_swipe[4]), (600, 1800))

    def test_scroll_rejects_invalid_swipe_fraction_before_any_gesture(self) -> None:
        """swipe_fraction 只接受 0.1 到 0.5 的数值，非法值在任何手势前被拒绝。"""

        with device_context(_FakeDevice, [_messages_xml()], name='b3-scroll-fraction-invalid') as (trace, device):
            actions = _actions(device)
            for value in (0.05, 0.6, True, 0.25j, "0.25", float("nan")):
                with self.subTest(swipe_fraction=value):
                    with self.assertRaises(ValueError):
                        actions.scroll_conversations("up", timeout_s=2.0, swipe_fraction=value)

        self.assertEqual([call for call in device.calls if call[0] == "swipe"], [])


if __name__ == "__main__":
    unittest.main()
