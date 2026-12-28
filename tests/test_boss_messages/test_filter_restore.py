"""验证 B3 会话筛选恢复与既有筛选保留语义。"""

from __future__ import annotations

import unittest

from dataclasses import replace
from unittest.mock import patch

from actions.boss import (
    BossActionError,
    ListPage,
    PageKind,
    PageState,
    messages,
)
from actions.device.interface import (
    DeviceError,
    DeviceKey,
    ForegroundApp,
)
from tests.support.factories import device_context

from tests.test_boss_messages.helpers import (
    _messages_xml,
    _messages_with_panel_shell_xml,
    _FakeDevice,
    _actions,
)


class BossMessagesFilterRestoreTests(unittest.TestCase):
    """覆盖 restore_conversation_filter 的取消、复用、回退、失败合同与遮挡恢复。"""

    def test_filter_restore_cancels_once_and_verifies_original_state(self) -> None:
        """原列表未筛选时只点一次唯一取消控件并核验恢复状态。"""

        with device_context(_FakeDevice, [
                _messages_xml(filter_active=True), _messages_xml(filter_active=False),
            ], name='b3-filter-restore') as (trace, device):
            result = _actions(device).restore_conversation_filter(
                original_active=False, timeout_s=2.0,
            )

        self.assertFalse(result.filter_active)
        self.assertEqual(result.filter_source, "unfiltered")
        self.assertIn("filter_cancelled_once", result.status_evidence)
        self.assertEqual([call[0] for call in device.calls].count("tap"), 1)

    def test_filter_restore_reuses_before_with_one_foreground_check(self) -> None:
        """新鲜 XML 直接定位取消；未筛选或原筛选保持时只核对前台、不读屏。"""

        for active, original in ((True, False), (False, False), (True, True)):
            with self.subTest(active=active, original=original), device_context(_FakeDevice, [
                    _messages_xml(filter_active=active), _messages_xml(),
                ], name='b3-restore-reuse') as (trace, device):
                actions = _actions(device)
                before = messages.parse_conversation_list(
                    PageState(PageKind.MESSAGES, actions.boss_package, ".MainActivity"),
                    _messages_xml(filter_active=active),
                )
                with patch.object(messages, "_read_list_snapshot", wraps=messages._read_list_snapshot) as reads, \
                        patch.object(messages, "_read_page", wraps=messages._read_page) as pages:
                    result = actions.restore_conversation_filter(
                        original_active=original, timeout_s=2.0, before=before,
                    )
                clicked = int(active and not original)
                self.assertEqual(reads.call_count, clicked)
                self.assertEqual(pages.call_count, clicked)
                if clicked:
                    self.assertFalse(reads.call_args.kwargs["include_screenshot"])
                self.assertEqual(device.dump_count, clicked)
                self.assertEqual([c[0] for c in device.calls].count("foreground"), 1 + clicked)
                self.assertEqual([c[0] for c in device.calls].count("tap"), clicked)
                self.assertNotIn("screenshot", [c[0] for c in device.calls])
                self.assertEqual(result.filter_active, original)
                self.assertTrue(result.ui_xml)

    def test_filter_restore_stale_or_missing_before_reads_full_snapshot(self) -> None:
        """旧 Activity、非 BOSS 前台、无 XML 或非列表证据均回退完整列表读取。"""

        for case in ("activity", "package", "xml", "page", "missing", "foreground_error"):
            with self.subTest(case=case), device_context(_FakeDevice, [_messages_xml(filter_active=True), _messages_xml()], name='b3-restore-fallback') as (trace, device):
                actions = _actions(device)
                before = ListPage(
                    items=(), filter_active=True, ui_xml=_messages_xml(filter_active=True),
                    page=PageState(PageKind.MESSAGES, actions.boss_package, ".MainActivity"),
                )
                fresh = ForegroundApp(actions.boss_package, ".MainActivity")
                foregrounds = [fresh] * 3
                if case == "activity":
                    foregrounds[0] = ForegroundApp(actions.boss_package, ".OtherActivity")
                elif case == "package":
                    foregrounds[0] = ForegroundApp("synthetic.other", ".MainActivity")
                elif case == "foreground_error":
                    foregrounds[0] = DeviceError(
                        operation="get_foreground_app", reason="synthetic_read_failure",
                    )
                elif case == "xml":
                    before = replace(before, ui_xml=None)
                elif case == "page":
                    before = replace(before, page=PageState(PageKind.CHAT))
                else:
                    before = None
                with patch.object(device, "get_foreground_app", side_effect=foregrounds), \
                        patch.object(messages, "_read_list_snapshot", wraps=messages._read_list_snapshot) as reads:
                    result = actions.restore_conversation_filter(
                        original_active=False, timeout_s=2.0, before=before,
                    )
                self.assertEqual(reads.call_count, 2)
                self.assertEqual(device.dump_count, 2)
                self.assertEqual([c[0] for c in device.calls].count("screenshot"), 1)
                self.assertEqual([c[0] for c in device.calls].count("tap"), 1)
                self.assertFalse(result.filter_active)

    def test_filter_restore_unusable_xml_falls_back_to_current_page(self) -> None:
        """缺失、损坏或无取消控件的 XML 回退读页，仍只取消一次并重新验证。"""

        for xml in (None, "<broken", "<hierarchy/>"):
            with self.subTest(xml=xml), device_context(_FakeDevice, [_messages_xml(filter_active=True), _messages_xml()], name='b3-restore-xml') as (trace, device):
                actions = _actions(device)
                listing = ListPage(
                    items=(), filter_active=True, ui_xml=xml,
                    page=PageState(PageKind.MESSAGES, actions.boss_package, ".MainActivity"),
                )
                real_read = messages._read_list_snapshot
                reads = [listing] if xml is None else []

                def read_snapshot(*args, **kwargs):
                    """仅为缺 XML 场景注入旧快照，点击后沿用真实合成设备验证。"""

                    return reads.pop(0) if reads else real_read(*args, **kwargs)

                with patch.object(messages, "_read_list_snapshot", side_effect=read_snapshot), \
                        patch.object(messages, "_read_page", wraps=messages._read_page) as pages:
                    result = actions.restore_conversation_filter(
                        original_active=False, timeout_s=2.0, before=listing,
                    )
                self.assertEqual(pages.call_count, 2)
                self.assertEqual(device.dump_count, 2)
                self.assertEqual([c[0] for c in device.calls].count("tap"), 1)
                self.assertNotIn("screenshot", [c[0] for c in device.calls])
                self.assertFalse(result.filter_active)

    def test_filter_restore_preserves_failure_contracts(self) -> None:
        """原筛选已改变时零点击；取消后仍筛选时只点击一次并返回 unknown 证据。"""

        for original, active, reason, clicks in (
            (True, False, "filter_original_state_changed", 0),
            (False, True, "filter_restore_unconfirmed", 1),
        ):
            with self.subTest(reason=reason), device_context(_FakeDevice, [_messages_xml(filter_active=active)], name='b3-restore-contract') as (trace, device):
                actions = _actions(device)
                before = ListPage(
                    items=(), filter_active=active, ui_xml=_messages_xml(filter_active=active),
                    page=PageState(PageKind.MESSAGES, actions.boss_package, ".MainActivity"),
                )
                with self.assertRaises(BossActionError) as raised:
                    actions.restore_conversation_filter(
                        original_active=original, timeout_s=2.0, before=before,
                    )
                self.assertEqual(raised.exception.reason, reason)
                self.assertEqual(raised.exception.effect_may_have_occurred, bool(clicks))
                self.assertEqual([c[0] for c in device.calls].count("tap"), clicks)

    def test_existing_filter_is_preserved_without_a_cancel_tap(self) -> None:
        """运行前已存在的筛选保持不动，不把恢复动作误用于用户状态。"""

        with device_context(_FakeDevice, [_messages_xml(filter_active=True)], name='b3-filter-preserve') as (trace, device):
            result = _actions(device).restore_conversation_filter(
                original_active=True, timeout_s=2.0,
            )

        self.assertTrue(result.filter_active)
        self.assertIn("original_filter_preserved", result.status_evidence)
        self.assertNotIn("tap", [call[0] for call in device.calls])

    def test_restore_recovers_cancel_control_after_panel_back(self) -> None:
        """恢复时 tv_filter 被面板遮挡，按一次 BACK 后重读并成功取消筛选。"""

        with device_context(_FakeDevice, [_messages_xml(filter_active=True)], name='b3-restore-covered') as (trace, device):
            dumps = [
                _messages_with_panel_shell_xml().replace('text="筛选"', 'text=""'),  # 初始状态不明确
                _messages_with_panel_shell_xml(),    # 取消控件被面板遮挡
                _messages_xml(filter_active=True),   # BACK 后重新可见取消控件
                _messages_xml(filter_active=False),  # 点击取消后的未筛选列表
            ]
            with patch.object(device, "dump_ui", side_effect=dumps):
                result = _actions(device).restore_conversation_filter(
                    original_active=False, timeout_s=2.0,
                )

        self.assertFalse(result.filter_active)
        self.assertIn("filter_cancelled_once", result.status_evidence)
        self.assertEqual(
            [call[1] for call in device.calls if call[0] == "press_key"], [DeviceKey.BACK],
        )
        self.assertEqual([call[0] for call in device.calls].count("tap"), 1)

    def test_restore_reports_unavailable_after_back_still_covered(self) -> None:
        """BACK 后重读仍被面板遮挡时稳定报 filter_cancel_control_unavailable。"""

        with device_context(_FakeDevice, [_messages_xml(filter_active=True)], name='b3-restore-covered-twice') as (trace, device):
            dumps = [
                _messages_with_panel_shell_xml().replace('text="筛选"', 'text=""'),
                _messages_with_panel_shell_xml(),
                _messages_with_panel_shell_xml(),
            ]
            with patch.object(device, "dump_ui", side_effect=dumps):
                with self.assertRaises(BossActionError) as raised:
                    _actions(device).restore_conversation_filter(
                        original_active=False, timeout_s=2.0,
                    )

        self.assertEqual(raised.exception.reason, "filter_cancel_control_unavailable")
        self.assertEqual(
            [call[1] for call in device.calls if call[0] == "press_key"], [DeviceKey.BACK],
        )
        self.assertNotIn("tap", [call[0] for call in device.calls])

    def test_restore_short_list_without_filter_control_needs_no_cancel_tap(self) -> None:
        """短列表 XML 无筛选控件/容器时判未筛选，恢复只读确认并零点击。"""

        short_xml = _messages_xml().replace(
            '<node resource-id="tv_filter" text="筛选" clickable="true" '
            'bounds="[859,383][1025,457]"/>',
            "",
            1,
        )
        with device_context(
            _FakeDevice, [short_xml], name="b3-restore-short-list",
        ) as (trace, device):
            result = _actions(device).restore_conversation_filter(
                original_active=False, timeout_s=2.0,
            )

        self.assertIs(result.filter_active, False)
        self.assertEqual(result.filter_source, "unfiltered")
        self.assertIn("filter_control_absent", result.status_evidence)
        self.assertIn("original_unfiltered_state_restored", result.status_evidence)
        self.assertNotIn("tap", [call[0] for call in device.calls])


if __name__ == "__main__":
    unittest.main()
