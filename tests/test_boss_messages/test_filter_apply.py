"""验证 B3 会话筛选应用、面板轮询与失败收尾语义。"""

from __future__ import annotations

import json
import tempfile
import unittest

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from actions.boss import (
    BossActionError,
    BossActions,
    PageKind,
    PageState,
    messages,
)
from actions.device.interface import (
    DeviceError,
    DeviceKey,
    ForegroundApp,
)
from actions.device.trace import TraceContext
from tests.support.clock import ClockTestCase
from tests.support.factories import (
    device_context,
    page_state,
)

from tests.test_boss_messages.helpers import (
    _messages_xml,
    _filter_panel_xml,
    _messages_with_panel_shell_xml,
    _FakeDevice,
    _FakeClock,
    _actions,
)


class BossMessagesFilterApplyTests(ClockTestCase):
    """覆盖 set_conversation_filter 的确认、复用、面板等待、诊断与失败收尾合同。"""

    def test_filter_requires_selection_confirmation_and_applied_result(self) -> None:
        """筛选需验证选中项、确定按钮和结果页取消控件，不能把 selected 当已应用。"""

        with device_context(_FakeDevice, [
                _messages_xml(), _filter_panel_xml(), _filter_panel_xml("未读"),
                _messages_xml(filter_active=True),
            ], name='b3-filter') as (trace, device):
            # 筛选入口第一次点击后，首份 XML 仍为列表；随后面板出现，无需再点入口。
            with patch.object(device, "dump_ui", side_effect=[
                _messages_xml(), _messages_xml(), _filter_panel_xml(),
                _filter_panel_xml("未读"), _messages_xml(filter_active=True),
            ]):
                result = _actions(device).set_conversation_filter("unread", timeout_s=2.0)

        self.assertEqual(result.filter_mode, "unread")
        self.assertTrue(result.filter_active)
        self.assertEqual(result.filter_source, "unread")
        self.assertIn("filter_option_selected", result.status_evidence)
        self.assertIn("filter_confirm_clicked", result.status_evidence)
        self.assertIn("filter_applied_cancel_control", result.status_evidence)
        self.assertEqual([call[0] for call in device.calls].count("tap"), 3)
        filter_point = ((859 + 1025) // 2, (383 + 457) // 2)
        self.assertEqual(
            sum(1 for call in device.calls
                if call[0] == "tap" and (call[1], call[2]) == filter_point),
            1,
            "面板在首次点击后的窗口内出现时不得补点第二次筛选",
        )

    def test_filter_before_reuses_xml_or_falls_back_without_changing_clicks(self) -> None:
        """有效列表省去初始读页；缺失、前台改变或读取失败回退，仍三次点击并确认。"""

        for case in ("fresh", "activity", "package", "xml", "page", "missing", "foreground_error"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as log_dir:
                device = _FakeDevice(TraceContext.create("filter-before", log_dir=log_dir), [
                    _messages_xml(), _filter_panel_xml(), _filter_panel_xml("未读"),
                    _messages_xml(filter_active=True),
                ])
                actions = _actions(device)
                before = messages.parse_conversation_list(
                    PageState(PageKind.MESSAGES, actions.boss_package, ".MainActivity"),
                    _messages_xml(),
                )
                if case == "activity":
                    before = replace(before, page=replace(before.page, activity=".OldActivity"))
                elif case == "xml":
                    before = replace(before, ui_xml=None)
                elif case == "page":
                    before = replace(before, page=PageState(PageKind.CHAT))
                elif case == "missing":
                    before = None
                fresh = ForegroundApp(actions.boss_package, ".MainActivity")
                foregrounds = [fresh] * 8
                if case == "package":
                    foregrounds[0] = ForegroundApp("synthetic.other", ".MainActivity")
                elif case == "foreground_error":
                    foregrounds[0] = DeviceError(operation="get_foreground_app", reason="synthetic")
                with patch.object(device, "get_foreground_app", side_effect=foregrounds) as foreground_read, \
                        patch.object(messages, "_read_list_snapshot", wraps=messages._read_list_snapshot) as reads:
                    result = actions.set_conversation_filter("unread", timeout_s=2.0, before=before)
                calls = [c[0] for c in device.calls]
                self.assertEqual(calls[:calls.index("tap")].count("dump_ui"), int(case != "fresh"))
                self.assertEqual(device.dump_count, 3 + int(case != "fresh"))
                self.assertEqual(foreground_read.call_count, 4 + int(case in {
                    "activity", "package", "foreground_error"}))
                self.assertEqual(reads.call_count, 1, "应用后的配对列表确认不能省略")
                self.assertEqual(calls.count("screenshot"), 1)
                self.assertEqual(calls.count("tap"), 3)
                self.assertTrue(result.filter_active)
                self.assertEqual(result.filter_mode, "unread")
                self.assertEqual(result.filter_source, "unread")
                self.assertIn("filter_confirm_clicked", result.status_evidence)

    def test_filter_before_keeps_page_and_application_failure_contracts(self) -> None:
        """复用不放宽筛选确认；失效证据不能掩盖当前登录、弹窗或未知页面。"""

        for case in ("unconfirmed", "login", "dialog", "unknown"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as log_dir:
                xml = {
                    "unconfirmed": _messages_xml(),
                    "login": '<hierarchy><node text="登录"/></hierarchy>',
                    "dialog": '<hierarchy><node resource-id="dialog"/></hierarchy>',
                    "unknown": '<hierarchy/>',
                }[case]
                device = _FakeDevice(TraceContext.create("filter-before-error", log_dir=log_dir), [
                    xml, _filter_panel_xml("未读"), _messages_xml(),
                ])
                before = messages.parse_conversation_list(
                    page_state(),
                    _messages_xml(),
                )
                if case != "unconfirmed":
                    before = replace(before, page=replace(before.page, activity=".OldActivity"))
                with self.assertRaises(BossActionError) as raised:
                    _actions(device).set_conversation_filter("unread", timeout_s=2.0, before=before)
                self.assertEqual(raised.exception.reason, "filter_application_unconfirmed"
                                 if case == "unconfirmed" else "unsupported_page")
                self.assertEqual(raised.exception.effect_may_have_occurred, case == "unconfirmed")
                self.assertEqual([c[0] for c in device.calls].count("tap"),
                                 2 if case == "unconfirmed" else 0)
                self.assertNotIn("press_key", [c[0] for c in device.calls])

    def test_filter_waits_for_stale_all_list_to_refresh_from_unread_filter(self) -> None:
        """点确定后首次仍读到旧“全部”视口时补读；刷新出未读列表才算应用。"""

        clock = _FakeClock()
        all_xml = _messages_xml().replace('resource-id="unread_badge" text="2"',
                                          'resource-id="unread_badge" text="0"')
        stale_active = _messages_xml(filter_active=True).replace(
            'resource-id="unread_badge" text="2"', 'resource-id="unread_badge" text="0"',
        )
        filtered_active = _messages_xml(filter_active=True).replace("张三", "李四")
        with device_context(_FakeDevice, [_messages_xml()], name='b3-filter-stale-refresh') as (trace, device):
            actions = _actions(device)
            before = messages.parse_conversation_list(
                PageState(PageKind.MESSAGES, actions.boss_package, ".MainActivity"),
                all_xml,
            )
            dumps = [
                _filter_panel_xml(), _filter_panel_xml("未读"),
                stale_active, filtered_active,
            ]
            with patch.object(device, "dump_ui", side_effect=dumps), \
                    patch.object(messages.time, "monotonic", clock.monotonic), \
                    patch.object(messages.time, "sleep", clock.sleep):
                result = actions.set_conversation_filter(
                    "unread", timeout_s=20.0, before=before,
                )

        self.assertEqual(result.filter_mode, "unread")
        self.assertTrue(result.filter_active)
        self.assertNotIn("filter_content_unconfirmed", result.status_evidence)
        self.assertEqual(result.items[0].ref.contact, "李四")
        self.assertEqual([call[0] for call in device.calls].count("tap"), 3)
        self.assertGreaterEqual(len(clock.sleeps), 1)
        self.assertLessEqual(sum(clock.sleeps), messages._FILTER_APPLY_POLL_INTERVAL * 2)

        state = {"stale": True}

        def persistent_dump(*_args, **_kwargs):
            """首次给面板，之后始终返回仍含已读行的旧“全部”列表。"""

            state["n"] = state.get("n", 0) + 1
            if state["n"] == 1:
                return _filter_panel_xml()
            if state["n"] == 2:
                return _filter_panel_xml("未读")
            return stale_active

        clock2 = _FakeClock()
        with device_context(_FakeDevice, [_messages_xml()], name='b3-filter-stale-flags') as (trace, device):
            actions = _actions(device)
            before = messages.parse_conversation_list(
                PageState(PageKind.MESSAGES, actions.boss_package, ".MainActivity"),
                all_xml,
            )
            with patch.object(device, "dump_ui", side_effect=persistent_dump), \
                    patch.object(messages.time, "monotonic", clock2.monotonic), \
                    patch.object(messages.time, "sleep", clock2.sleep):
                stale = actions.set_conversation_filter(
                    "unread", timeout_s=20.0, before=before,
                )

        self.assertTrue(stale.filter_active)
        self.assertIn("filter_content_unconfirmed", stale.status_evidence)
        self.assertEqual(len(clock2.sleeps), messages._FILTER_APPLY_MAX_READS - 1)

    def test_filter_option_outside_panel_container_is_not_clicked(self) -> None:
        """面板容器外伪造的同名选项不参与定位，缺目标选项时如实失败。"""

        clock = _FakeClock()
        decoy_panel = _filter_panel_xml("全部").replace(
            '<node resource-id="tv_option_name" text="未读" bounds="[385,1146][685,1254]" '
            'selected="false"/>', '',
            1,
        ).replace(
            "</hierarchy>",
            '<node resource-id="ll_options" clickable="true" bounds="[385,1146][685,1254]">'
            '<node resource-id="tv_option_name" text="未读" bounds="[385,1146][685,1254]"/>'
            "</node></hierarchy>",
            1,
        )
        def decoy_dump(*_args, **_kwargs):
            """首次读列表，点击筛选后始终返回只有面板外同名选项的页面。"""

            calls = getattr(decoy_dump, "calls", 0) + 1
            decoy_dump.calls = calls
            return _messages_xml() if calls == 1 else decoy_panel

        with device_context(_FakeDevice, [_messages_xml()], name='b3-filter-decoy-option') as (trace, device):
            with patch.object(device, "dump_ui", side_effect=decoy_dump), \
                    patch.object(messages.time, "monotonic", clock.monotonic), \
                    patch.object(messages.time, "sleep", clock.sleep):
                with self.assertRaises(BossActionError) as raised:
                    _actions(device).set_conversation_filter("unread", timeout_s=1.0)

        self.assertEqual(raised.exception.reason, "filter_option_unavailable")
        filter_point = ((859 + 1025) // 2, (383 + 457) // 2)
        taps = [call for call in device.calls if call[0] == "tap"]
        self.assertEqual(len(taps), 1)
        self.assertEqual((taps[0][1], taps[0][2]), filter_point)

    def test_filter_waits_for_target_option_past_panel_shell(self) -> None:
        """容器展开但目标选项未渲染时继续轮询；选项出现后再选中、确认并核验结果。"""

        clock = _FakeClock()
        dumps = [
            _messages_xml(),                      # 初始读取：列表
            _messages_xml(),                      # 第一次轮询：仍无面板
            _messages_with_panel_shell_xml(),     # 第二次轮询：容器出现，选项未渲染
            _filter_panel_xml(),                  # 第三次轮询：目标选项出现
            _filter_panel_xml("未读"),            # 点击选项后
            _messages_xml(filter_active=True),    # 点击确定后
        ]
        with device_context(_FakeDevice, [_messages_xml()], name='b3-filter-poll') as (trace, device):
            with patch.object(device, "dump_ui", side_effect=dumps), \
                    patch.object(messages.time, "monotonic", clock.monotonic), \
                    patch.object(messages.time, "sleep", clock.sleep):
                result = _actions(device).set_conversation_filter("unread", timeout_s=20.0)

        self.assertEqual(result.filter_mode, "unread")
        self.assertTrue(result.filter_active)
        self.assertEqual([call[0] for call in device.calls].count("tap"), 3)
        self.assertGreaterEqual(len(clock.sleeps), 2)
        self.assertLessEqual(sum(clock.sleeps), messages._FILTER_PANEL_WAIT_SECONDS)

    def test_missing_target_option_reports_stable_error_without_option_tap(self) -> None:
        """面板已展开但目标选项始终缺失时如实失败，且不点击任何选项坐标。"""

        clock = _FakeClock()
        shell = _messages_with_panel_shell_xml(("全部", "未读"))
        state = {"n": 0}

        def dump(*_args, **_kwargs):
            """首次读取返回列表，其余始终返回缺少目标选项的面板。"""
            state["n"] += 1
            return _messages_xml() if state["n"] == 1 else shell

        with device_context(_FakeDevice, [_messages_xml()], name='b3-filter-missing') as (trace, device):
            with patch.object(device, "dump_ui", side_effect=dump), \
                    patch.object(messages.time, "monotonic", clock.monotonic), \
                    patch.object(messages.time, "sleep", clock.sleep):
                with self.assertRaises(BossActionError) as raised:
                    _actions(device).set_conversation_filter("read", timeout_s=10.0)

        self.assertEqual(raised.exception.reason, "filter_option_unavailable")
        self.assertTrue(raised.exception.effect_may_have_occurred)
        self.assertEqual([call[0] for call in device.calls].count("tap"), 1)
        self.assertLessEqual(sum(clock.sleeps), messages._FILTER_PANEL_WAIT_SECONDS + 1e-6)

    def test_filter_panel_wait_survives_slow_reads(self) -> None:
        """每次读取约耗 3 秒时，仍能在等待上限内完成第二次轮询读取并找到目标选项。"""

        clock = _FakeClock()
        reads = [
            _messages_xml(),          # 初始读取
            _messages_xml(),          # 第一次轮询：无面板
            _filter_panel_xml(),      # 第二次轮询：目标选项出现
            _filter_panel_xml("未读"),
            _messages_xml(filter_active=True),
        ]
        state = {"n": 0}

        def slow_dump(*_args, **_kwargs):
            """每次 UI 读取推进 3 秒，模拟真机 dump 的耗时。"""
            clock.now += 3.0
            xml = reads[min(state["n"], len(reads) - 1)]
            state["n"] += 1
            return xml

        with device_context(_FakeDevice, [_messages_xml()], name='b3-filter-slow') as (trace, device):
            with patch.object(device, "dump_ui", side_effect=slow_dump), \
                    patch.object(messages.time, "monotonic", clock.monotonic), \
                    patch.object(messages.time, "sleep", clock.sleep):
                result = _actions(device).set_conversation_filter("unread", timeout_s=25.0)

        self.assertEqual(result.filter_mode, "unread")
        self.assertTrue(result.filter_active)
        self.assertGreaterEqual(state["n"], 3)  # 至少完成第二次轮询读取
        self.assertEqual([call[0] for call in device.calls].count("tap"), 3)

    def test_filter_panel_wait_does_not_sleep_past_tiny_budget(self) -> None:
        """剩余预算极小时轮询不越界睡眠，也不猜测点击选项坐标。"""

        clock = _FakeClock()
        with device_context(_FakeDevice, [_messages_xml()], name='b3-filter-budget') as (trace, device):
            with patch.object(messages.time, "monotonic", clock.monotonic), \
                    patch.object(messages.time, "sleep", clock.sleep):
                with self.assertRaises(BossActionError) as raised:
                    _actions(device).set_conversation_filter("read", timeout_s=0.1)

        self.assertIn(raised.exception.reason, {"timeout", "filter_option_unavailable"})
        self.assertTrue(raised.exception.effect_may_have_occurred)
        self.assertLessEqual(sum(clock.sleeps), 0.1 + 1e-6)
        self.assertEqual([call[0] for call in device.calls].count("tap"), 1)

    def test_filter_reopens_once_when_first_tap_shows_no_panel(self) -> None:
        """首次点击后窗口内既无面板也无选项，重读仍为“筛选”时补点一次并成功。"""

        clock = _FakeClock()
        with device_context(_FakeDevice, [
                _messages_xml(),                      # 初始读取：列表
                _messages_xml(),                      # 第一次点击后：窗口内无面板
                _filter_panel_xml(),                  # 第二次点击后：面板出现并含目标选项
                _filter_panel_xml("未读"),            # 点击选项后
                _messages_xml(filter_active=True),    # 点击确定后
            ], name='b3-filter-reopen') as (trace, device):
            with patch.object(messages.time, "monotonic", clock.monotonic), \
                    patch.object(messages.time, "sleep", clock.sleep):
                result = _actions(device).set_conversation_filter("unread", timeout_s=40.0)

        filter_point = ((859 + 1025) // 2, (383 + 457) // 2)
        filter_taps = [
            call for call in device.calls
            if call[0] == "tap" and (call[1], call[2]) == filter_point
        ]
        self.assertEqual(result.filter_mode, "unread")
        self.assertTrue(result.filter_active)
        self.assertEqual(len(filter_taps), 2, "首次无面板后应补点一次筛选")
        self.assertEqual([call[0] for call in device.calls].count("tap"), 4)

    def test_filter_reports_diagnostics_after_two_missing_panel_attempts(self) -> None:
        """两次点击都无面板/目标选项时如实失败，参数摘要正确且不点选项坐标。"""

        clock = _FakeClock()
        with device_context(_FakeDevice, [_messages_xml()], name='b3-filter-diagnostics') as (trace, device):
            with patch.object(messages.time, "monotonic", clock.monotonic), \
                    patch.object(messages.time, "sleep", clock.sleep):
                with self.assertRaises(BossActionError) as raised:
                    _actions(device).set_conversation_filter("read", timeout_s=60.0)
            records = [
                json.loads(line)
                for line in Path(trace.log_path).read_text(encoding="utf-8").splitlines()
            ]

        error = raised.exception
        self.assertEqual(error.reason, "filter_option_unavailable")
        self.assertTrue(error.effect_may_have_occurred)
        self.assertFalse(error.parameters["panel_container"])
        self.assertFalse(error.parameters["has_target_option"])
        self.assertEqual(error.parameters["attempts"], 2)
        self.assertGreater(error.parameters["node_count"], 0)
        filter_point = ((859 + 1025) // 2, (383 + 457) // 2)
        taps = [call for call in device.calls if call[0] == "tap"]
        self.assertEqual(taps, [call for call in taps if (call[1], call[2]) == filter_point])
        self.assertEqual(len(taps), 2, "两次点击都应对准筛选入口，不得猜点选项坐标")
        diagnostics = [row for row in records if row.get("event") == "filter_diagnostics"]
        self.assertEqual(len(diagnostics), 1)
        self.assertEqual(diagnostics[0]["parameters"]["attempts"], 2)
        self.assertFalse(diagnostics[0]["parameters"]["panel_container"])
        self.assertFalse(diagnostics[0]["parameters"]["has_target_option"])

    def test_filter_retry_does_not_tap_past_exhausted_budget(self) -> None:
        """首次窗口耗尽总预算时，不因补点逻辑越过预算再点一次筛选。"""

        clock = _FakeClock()
        with device_context(_FakeDevice, [_messages_xml()], name='b3-filter-retry-budget') as (trace, device):
            with patch.object(messages.time, "monotonic", clock.monotonic), \
                    patch.object(messages.time, "sleep", clock.sleep):
                with self.assertRaises(BossActionError) as raised:
                    _actions(device).set_conversation_filter("read", timeout_s=10.0)

        filter_point = ((859 + 1025) // 2, (383 + 457) // 2)
        taps = [call for call in device.calls if call[0] == "tap"]
        self.assertEqual(raised.exception.reason, "timeout")
        self.assertEqual(len(taps), 1)
        self.assertEqual((taps[0][1], taps[0][2]), filter_point)
        self.assertLessEqual(sum(clock.sleeps), 10.0 + 1e-6)

    def test_active_filter_only_cancel_control_not_matched_as_apply_entry(self) -> None:
        """激活筛选只有取消筛选文案时，set_conversation_filter 不得误点该控件。"""

        with device_context(_FakeDevice, [
                _messages_xml(filter_active=True),
            ], name='b3-filter-active-apply') as (trace, device):
            with self.assertRaises(BossActionError) as raised:
                _actions(device).set_conversation_filter("unread", timeout_s=2.0)

        self.assertEqual(raised.exception.reason, "target_unavailable")
        self.assertFalse(raised.exception.effect_may_have_occurred)
        self.assertEqual([call[0] for call in device.calls].count("tap"), 0)

    def test_filter_failure_closes_panel_with_one_back(self) -> None:
        """面板已展开但目标选项缺失时，失败前按一次 BACK 关闭并确认回到未筛选列表。"""

        clock = _FakeClock()
        shell = _messages_with_panel_shell_xml(("全部", "未读"))
        state = {"panel": True}

        def dump(*_args, **_kwargs):
            """面板期间返回缺目标选项的面板，BACK 之后返回未筛选列表。"""

            return shell if state["panel"] else _messages_xml()

        with device_context(_FakeDevice, [_messages_xml()], name='b3-filter-close') as (trace, device):
            device.on_back = lambda: state.update(panel=False)
            with patch.object(device, "dump_ui", side_effect=dump), \
                    patch.object(messages.time, "monotonic", clock.monotonic), \
                    patch.object(messages.time, "sleep", clock.sleep):
                with self.assertRaises(BossActionError) as raised:
                    _actions(device).set_conversation_filter("read", timeout_s=10.0)

        self.assertEqual(raised.exception.reason, "filter_option_unavailable")
        self.assertEqual(
            [call[1] for call in device.calls if call[0] == "press_key"], [DeviceKey.BACK],
        )
        self.assertFalse(state["panel"], "失败收尾应关闭筛选面板")
        self.assertEqual([call[0] for call in device.calls].count("tap"), 1)

    def test_filter_failure_after_confirm_does_not_press_back(self) -> None:
        """点击“确定”之后失败不得再按 BACK，并保留可能副作用。"""

        with device_context(_FakeDevice, [
                _messages_xml(), _filter_panel_xml("已读"), _messages_xml(),
            ], name='b3-filter-confirmed') as (trace, device):
            with self.assertRaises(BossActionError) as raised:
                _actions(device).set_conversation_filter("read", timeout_s=2.0)

        self.assertEqual(raised.exception.reason, "filter_application_unconfirmed")
        self.assertTrue(raised.exception.effect_may_have_occurred)
        self.assertNotIn("press_key", [call[0] for call in device.calls])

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
