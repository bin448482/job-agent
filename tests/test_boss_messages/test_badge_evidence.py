"""验证会话行未读角标、截图配对与 PNG 解码证据语义。"""

from __future__ import annotations

import struct
import unittest
import zlib

from unittest.mock import patch

from actions.boss import messages
from actions.device.interface import DeviceError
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
    _png_chunk,
    _blank_screen_png,
    _filtered_png,
    _badge_screen_png,
    _messages_xml,
    _real_structure_list_xml,
    _FakeDevice,
    _actions,
)


class BossMessagesBadgeEvidenceTests(unittest.TestCase):
    """覆盖角标/截图/PNG 解码对未读证据的确认、unknown 保持与容错边界。"""

    def test_empty_or_numeric_badge_text_without_red_image_stays_unknown(self) -> None:
        """空角标容器或任意数字文本都不能单独证明未读。"""

        xml = _messages_xml().replace(
            '<node class="android.widget.TextView" resource-id="unread_badge" text="2" '
            'bounds="[149,522][193,566]"/>',
            '<node resource-id="noise_label" text="7"/>',
            1,
        )
        with ctx('b3-numeric-noise') as trace:
            result = _actions(_FakeDevice(trace, [xml])).read_conversation_list(timeout_s=2.0)

        self.assertIsNone(result.items[0].unread)
        self.assertEqual(result.items[0].unread_evidence, "no_visible_unread_marker")
        self.assertEqual(result.items[0].filter_source, "unfiltered")

    def test_screenshot_failure_preserves_unknown_unread_state(self) -> None:
        """角标截图失败时保留行身份，但未读状态继续 unknown。"""

        xml = _messages_xml().replace(
            '<node class="android.widget.TextView" resource-id="unread_badge" text="2" '
            'bounds="[149,522][193,566]"/>',
            '<node resource-id="noise_label" text="7"/>',
            1,
        )
        with device_context(_FakeDevice, [xml], name='b3-screenshot-failure') as (trace, device):
            device.screenshot_error = DeviceError(operation="screenshot", reason="read_failed")
            result = _actions(device).read_conversation_list(timeout_s=2.0)

        self.assertIsNone(result.items[0].unread)
        self.assertEqual(result.items[0].unread_evidence, "screenshot_read_failed")
        self.assertEqual(result.items[0].filter_source, "unfiltered")

    def test_small_badge_view_red_dot_or_count_confirms_unread(self) -> None:
        """无独立 overlay 时仅小角标容器可凭配对红点或计数文本确认未读。"""

        base = _messages_xml().replace(
            '<node class="android.widget.TextView" resource-id="badge_overlay" text="" '
            'bounds="[149,522][193,566]"/>', '', 1,
        ).replace(
            '<node class="android.widget.TextView" resource-id="unread_badge" text="2" '
            'bounds="[149,522][193,566]"/>', '', 1,
        ).replace(
            '<node resource-id="badge_view" class="android.widget.FrameLayout" '
            'bounds="[55,522][193,660]"/>',
            '<node resource-id="badge_view" class="android.widget.FrameLayout" '
            'bounds="[149,522][193,566]"/>',
            1,
        )
        with device_context(_FakeDevice, [base], name='b3-small-badge-red') as (trace, device):
            device.screenshot_bytes = _badge_screen_png((149, 522, 193, 566))
            red = _actions(device).read_conversation_list(timeout_s=3.0)
        self.assertTrue(red.items[0].unread)
        self.assertEqual(red.items[0].unread_evidence, "screenshot_red_badge")
        self.assertIsNone(red.items[0].unread_count)

        counted = base.replace(
            '<node resource-id="badge_view" class="android.widget.FrameLayout" '
            'bounds="[149,522][193,566]"/>',
            '<node resource-id="badge_view" class="android.widget.FrameLayout" text="1" '
            'bounds="[149,522][193,566]"/>',
            1,
        )
        with device_context(_FakeDevice, [counted], name='b3-small-badge-count') as (trace, device):
            device.screenshot_bytes = _blank_screen_png()
            numeric = _actions(device).read_conversation_list(timeout_s=3.0)
        self.assertTrue(numeric.items[0].unread)
        self.assertEqual(numeric.items[0].unread_count, 1)
        self.assertEqual(numeric.items[0].unread_evidence, "visible_badge_count")

    def test_screenshot_red_badge_can_confirm_only_its_xml_aligned_row(self) -> None:
        """配对截图红色像素仅确认边界一致的对应行，其他行保持 unknown。"""

        xml = _messages_xml().replace(
            '<node class="android.widget.TextView" resource-id="unread_badge" text="2" '
            'bounds="[149,522][193,566]"/>',
            '',
            1,
        )
        with device_context(_FakeDevice, [xml], name='b3-red-badge') as (trace, device):
            device.screenshot_bytes = _badge_screen_png((149, 522, 193, 566))
            result = _actions(device).read_conversation_list(timeout_s=3.0)

        self.assertEqual(result.items[0].unread, True)
        self.assertEqual(result.items[0].unread_evidence, "screenshot_red_badge")
        self.assertIsNone(result.items[0].unread_count)
        self.assertIsNone(result.items[1].unread)

    def test_missing_filter_control_keeps_red_badge_unread_candidates(self) -> None:
        """短列表无筛选按钮时按未筛选保留缺控件证据，仍由 XML 角标或截图红点确认未读。"""

        filter_node = (
            '<node resource-id="tv_filter" text="筛选" clickable="true" '
            'bounds="[859,383][1025,457]"/>'
        )
        visible_badge_xml = _messages_xml().replace(filter_node, "", 1)
        with device_context(
            _FakeDevice, [visible_badge_xml], name="b3-short-list-visible-badge",
        ) as (trace, device):
            device.screenshot_bytes = _blank_screen_png()
            visible = _actions(device).read_conversation_list(timeout_s=3.0)
        self.assertIs(visible.filter_active, False)
        self.assertEqual(visible.filter_source, "unfiltered")
        self.assertIn("filter_control_absent", visible.status_evidence)
        self.assertTrue(visible.items[0].unread)
        self.assertEqual(visible.items[0].unread_evidence, "visible_badge_count")
        self.assertIsNone(visible.items[1].unread)

        screenshot_xml = visible_badge_xml.replace(
            '<node class="android.widget.TextView" resource-id="badge_overlay" text="" '
            'bounds="[149,522][193,566]"/>', "", 1,
        ).replace(
            '<node class="android.widget.TextView" resource-id="unread_badge" text="2" '
            'bounds="[149,522][193,566]"/>', "", 1,
        ).replace(
            '<node resource-id="badge_view" class="android.widget.FrameLayout" '
            'bounds="[55,522][193,660]"/>',
            '<node resource-id="badge_view" class="android.widget.FrameLayout" '
            'bounds="[149,522][193,566]"/>',
            1,
        )
        with device_context(
            _FakeDevice, [screenshot_xml], name="b3-short-list-screenshot-badge",
        ) as (trace, device):
            device.screenshot_bytes = _badge_screen_png((149, 522, 193, 566))
            screenshot = _actions(device).read_conversation_list(timeout_s=3.0)
        self.assertIs(screenshot.filter_active, False)
        self.assertEqual(screenshot.filter_source, "unfiltered")
        self.assertIn("filter_control_absent", screenshot.status_evidence)
        self.assertTrue(screenshot.items[0].unread)
        self.assertEqual(screenshot.items[0].unread_evidence, "screenshot_red_badge")

    def test_lazy_png_decode_skips_pixels_without_overlay(self) -> None:
        """无唯一 overlay 时不触发惰性像素解码，仍稳定产出 badge_subcontrol_unavailable。"""

        with device_context(_FakeDevice, [_real_structure_list_xml()], name='b3-lazy-skip') as (trace, device):
            with patch.object(
                messages, "_decode_png_rows", side_effect=AssertionError("pixels decoded"),
            ):
                result = _actions(device).read_conversation_list(timeout_s=2.0)

        self.assertIsNone(result.items[0].unread)
        self.assertEqual(result.items[0].unread_evidence, "badge_subcontrol_unavailable")

    def test_lazy_png_decode_matches_all_row_filters(self) -> None:
        """惰性解码覆盖 PNG 行过滤器 0–4，像素行与红像素统计和原始值一致。"""

        width, height = 24, 10
        rows: list[bytes] = []
        for y in range(height):
            row = bytearray()
            for x in range(width):
                if 6 <= x < 16 and 3 <= y < 8:
                    row.extend((220, 20, 20, 255))
                elif x == 0 and y == 0:
                    row.extend((220, 20, 20, 120))
                else:
                    row.extend((250, 250, 250, 255))
            rows.append(bytes(row))
        png = _filtered_png(width, height, 4, rows, [y % 5 for y in range(height)])

        frame = messages._decode_png(png)

        self.assertEqual((frame.width, frame.height, frame.channels), (width, height, 4))
        self.assertEqual(frame.rows, tuple(bytearray(row) for row in rows))
        self.assertEqual(messages._red_pixels(frame, (6, 3, 16, 8)), (50, 50))
        self.assertEqual(messages._red_pixels(frame, (0, 0, 1, 1)), (0, 1))

    def test_corrupt_png_still_reports_screenshot_invalid(self) -> None:
        """损坏、截断或不支持 PNG 仍在列表解析阶段收敛为 screenshot_invalid，不抛出。"""

        no_badge = _messages_xml().replace(
            '<node class="android.widget.TextView" resource-id="unread_badge" text="2" '
            'bounds="[149,522][193,566]"/>',
            '',
            1,
        )
        small_valid = _filtered_png(2, 2, 3, [b"\xff" * 6] * 2, [0, 0])
        grayscale_header = struct.pack(">IIBBBBB", 2, 2, 8, 0, 0, 0, 0)
        unsupported = b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", grayscale_header) + _png_chunk(
            b"IDAT", zlib.compress(b"\x00\x00\x00" * 2)
        ) + _png_chunk(b"IEND", b"")
        bad_inputs = (
            b"\x89PNG\r\n\x1a\nnot-a-real-png",
            small_valid[:-20],
            unsupported,
        )
        for index, bad_png in enumerate(bad_inputs):
            with self.subTest(index=index), device_context(
                _FakeDevice, [no_badge], name=f'b3-corrupt-png-{index}'
            ) as (trace, device):
                device.screenshot_bytes = bad_png
                result = _actions(device).read_conversation_list(timeout_s=2.0)

            self.assertIsNone(result.items[0].unread)
            self.assertEqual(result.items[0].unread_evidence, "screenshot_invalid")

    def test_invalid_png_filter_converges_without_raising(self) -> None:
        """惰性像素解码时才发现的非法过滤器收敛为 screenshot_invalid，不冒出解析。"""

        width, height = 1080, 2400
        scanlines = bytearray()
        for y in range(height):
            scanlines.append(5 if y == 0 else 0)
            scanlines.extend(b"\xff\xff\xff" * width)
        header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
        bad_filter = b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", header) + _png_chunk(
            b"IDAT", zlib.compress(scanlines)
        ) + _png_chunk(b"IEND", b"")
        # 保留唯一 badge overlay 但移除 XML 角标，使未读证据取决于像素统计。
        no_badge = _messages_xml().replace(
            '<node class="android.widget.TextView" resource-id="unread_badge" text="2" '
            'bounds="[149,522][193,566]"/>',
            '',
            1,
        )
        with device_context(_FakeDevice, [no_badge], name='b3-bad-filter') as (trace, device):
            device.screenshot_bytes = bad_filter
            result = _actions(device).read_conversation_list(timeout_s=3.0)

        self.assertIsNone(result.items[0].unread)
        self.assertEqual(result.items[0].unread_evidence, "screenshot_invalid")

    def test_real_row_without_badge_subcontrol_stays_unknown_not_read(self) -> None:
        """回放真实完整会话行：缺少角标子控件时未读与清理候选仍为 unknown。"""

        frames = [
            frame for _, frame in catalog_frames(self)
            if frame["frame_id"] == _REPLAY_MESSAGE_FRAME_ID
            and frame["page_type"] == "messages"
            and frame["pair_status"] == "paired"
        ]
        self.assertEqual(len(frames), 1, "fixture=3eaf8c63d3422913 category=messages reason=fixture_missing")
        frame = frames[0]

        with device_context(_FakeDevice, [frame_xml(frame)], name='b3-replay-row-unknown') as (trace, device):
            device.screenshot_bytes = (CORPUS_ROOT / frame["files"]["png"]).read_bytes()
            result = _actions(device).read_conversation_list(timeout_s=2.0)

        complete_rows = [
            item for item in result.items
            if "row_incomplete_or_clipped" not in item.row_evidence
        ]
        self.assertTrue(complete_rows, "fixture=3eaf8c63d3422913 category=messages reason=no_complete_rows")
        summary = complete_rows[0]
        self.assertEqual(summary.kind, messages.ConversationKind.HR)
        self.assertIsNone(summary.unread)
        self.assertEqual(summary.unread_evidence, "badge_subcontrol_unavailable")
        # 清理分类：无我方已读证据时不得进入候选。
        from workflows.boss.message_cleanup import classify_cleanup_candidate, cleanup_cutoff
        from datetime import datetime

        now = datetime(2030, 1, 1, 0, 0, 0)
        self.assertEqual(
            classify_cleanup_candidate(summary, now=now, cutoff=cleanup_cutoff(now, 7)),
            "unread_unknown",
        )

    def test_outbound_receipt_preview_is_not_our_side_read(self) -> None:
        """发出的消息预览回执 [已读]/[送达] 只描述对方读我方消息，不能证明我方已读。"""

        for index, receipt in enumerate(("[已读]", "[送达]")):
            with self.subTest(receipt=receipt), device_context(_FakeDevice, [_real_structure_list_xml(receipt=receipt)], name=f'b3-receipt-{index}') as (trace, device):
                result = _actions(device).read_conversation_list(timeout_s=2.0)

                summary = result.items[0]
                self.assertIsNone(summary.unread)
                self.assertEqual(summary.unread_evidence, "badge_subcontrol_unavailable")

    def test_red_avatar_pixels_do_not_prove_read_or_unread(self) -> None:
        """头像本身是红色时既不能判我方已读也不能判未读；缺少角标子控件保持 unknown。"""

        with device_context(_FakeDevice, [_real_structure_list_xml()], name='b3-red-avatar') as (trace, device):
            # 整块头像填充纯红，模拟真机红色头像；无角标子控件时不得据此判定。
            device.screenshot_bytes = _badge_screen_png((55, 378, 193, 516))
            result = _actions(device).read_conversation_list(timeout_s=2.0)

        summary = result.items[0]
        self.assertIsNone(summary.unread)
        self.assertEqual(summary.unread_evidence, "badge_subcontrol_unavailable")

    def test_clipped_or_missing_screenshot_row_stays_unknown(self) -> None:
        """行越出视口或截图缺失时不因空 badge_view 判读，保持 unknown。"""

        clipped = _real_structure_list_xml(row_bounds="[0,2130][1080,2340]")
        with ctx('b3-clipped') as trace:
            clipped_result = _actions(_FakeDevice(trace, [clipped])).read_conversation_list(timeout_s=2.0)
        self.assertIsNone(clipped_result.items[0].unread)
        self.assertEqual(clipped_result.items[0].unread_evidence, "row_incomplete_or_clipped")

        with device_context(_FakeDevice, [_real_structure_list_xml()], name='b3-no-shot') as (trace, device):
            device.screenshot_error = DeviceError(operation="screenshot", reason="read_failed")
            no_shot = _actions(device).read_conversation_list(timeout_s=2.0)
        self.assertIsNone(no_shot.items[0].unread)
        self.assertEqual(no_shot.items[0].unread_evidence, "screenshot_read_failed")


if __name__ == "__main__":
    unittest.main()
