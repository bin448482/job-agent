"""验证 BOSS 页面识别、共享 trace 与动作失败合同。"""

from __future__ import annotations

import json
import re
import struct
import tempfile
import unittest
import xml.etree.ElementTree as ET
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from actions.boss import (
    BossActionError, BossActions, ConversationRef, JobsSource, NavigationTarget,
    PageKind, PageState, RecoveryEvidence,
)
from actions.boss import dialog_candidates, navigation
from actions.device.interface import DeviceError, DeviceKey, ForegroundApp
from actions.device.trace import TraceContext
from tests.support.clock import ClockTestCase
from tests.support.fakes import SnapshotDevice
from tests.support.factories import device_context, snapshot
from tests.support.xml import (
    dialog_page,
    hierarchy,
    inline_attachment_consent_card,
    node,
)
from tests.replay.conversation_fixtures import catalog_frames, frame_xml


def _replay_snapshot(
    test_case: unittest.TestCase, producer: str, frame_id: str, phase: str,
    *, fallback_activity: str = ".MainActivity",
) -> tuple[str, str, str]:
    """按 producer/阶段读取可解析帧；缺前台时明确沿用 fake 的 Activity。"""

    frames = [
        (run, frame) for run, frame in catalog_frames(test_case)
        if frame["frame_id"] == frame_id
    ]
    test_case.assertEqual(len(frames), 1, f"fixture={frame_id} reason=fixture_missing")
    run, frame = frames[0]
    test_case.assertEqual(run["producer"], producer)
    test_case.assertEqual(frame["boundary"]["phase"], phase)
    xml = frame_xml(frame)
    import xml.etree.ElementTree as ET

    ET.fromstring(xml)
    foreground = frame["foreground"]
    if foreground is None:
        return "com.hpbr.bosszhipin", fallback_activity, xml
    return foreground["package"], foreground["activity"], xml


class _FakeDevice(SnapshotDevice):
    """导航替身保留每次调用的超时与父 operation ID。"""

    def __init__(self, trace, snapshots):
        """保存包含包名和 Activity 的快照，BACK 可推进页面。"""
        super().__init__(trace, snapshots, device_alias="device-test",
                         screenshot=b"\x89PNG\r\n\x1a\nsynthetic-evidence")
        self.advance_on_back = True

    def _record(self, name, *args, timeout_s, parent_operation_id):
        """使用导航断言依赖的扁平参数加超时格式。"""
        self.calls.append((name, *args, timeout_s))
        self.parents.append(parent_operation_id)


class _SequencedReadDevice(_FakeDevice):
    """每次 dump_ui 后推进合成快照，复用共享设备的读页推进能力。"""

    def __init__(self, trace, snapshots):
        """启用读页后推进，模拟启动阶段多次读页才识别稳定页。"""
        super().__init__(trace, snapshots)
        self.advance_on_dump = True


def _navigation_labels(*, jobs_clickable: bool = True, duplicate_jobs: bool = False) -> str:
    """构造只有职位和消息底部入口的合成 UI 标签。"""

    clickable = "true" if jobs_clickable else "false"
    jobs = f'<node text="职位" clickable="{clickable}" bounds="[0,2200][300,2400]"/>'
    if duplicate_jobs:
        jobs += '<node text="职位" clickable="true" bounds="[600,2200][900,2400]"/>'
    return jobs + '<node text="消息" clickable="true" bounds="[300,2200][600,2400]"/>'


def _jobs_xml() -> str:
    """构造带有明确推荐标签和薪资的合成职位列表。"""

    return (
        "<hierarchy><node text=\"推荐\"/><node text=\"后端工程师\"/>"
        "<node text=\"20-30K\"/>" + _navigation_labels() + "</hierarchy>"
    )


def _messages_xml(*, jobs_clickable: bool = True, duplicate_jobs: bool = False) -> str:
    """构造可识别消息筛选和底部导航的合成 UI。"""

    return (
        "<hierarchy><node text=\"全部\"/><node text=\"未读\"/><node text=\"已读\"/>"
        "<node text=\"发布了新职位\"/>"
        + _navigation_labels(jobs_clickable=jobs_clickable, duplicate_jobs=duplicate_jobs)
        + "</hierarchy>"
    )


def _message_rows_xml() -> str:
    """构造真实会话列表形态：筛选面板未展开，仅可见行资源 ID。"""

    return (
        "<hierarchy>"
        "<node resource-id=\"com.hpbr.bosszhipin:id/search\" class=\"android.widget.EditText\"/>"
        "<node resource-id=\"com.hpbr.bosszhipin:id/recyclerView\">"
        "<node><node resource-id=\"com.hpbr.bosszhipin:id/tv_name\" text=\"示例\"/>"
        "<node resource-id=\"com.hpbr.bosszhipin:id/tv_msg\" text=\"已发送\"/>"
        "<node resource-id=\"com.hpbr.bosszhipin:id/tv_time_v2\" text=\"昨天\"/></node>"
        "</node>"
        + _navigation_labels()
        + "</hierarchy>"
    )


def _detail_xml() -> str:
    """构造合成职位详情页面。"""

    return '<hierarchy><node text="职位描述"/><node text="继续沟通"/></hierarchy>'


def _chat_xml(*, include_send: bool = True) -> str:
    """构造聊天输入与可选发送标签；发送控件在真实页面可无文字。"""
    return hierarchy(
        node(text="聊天")
        + node(class_="android.widget.EditText", resource_id="com.hpbr.bosszhipin:id/editText_with_scrollbar")
        + node(resource_id="com.hpbr.bosszhipin:id/tv_content_text", text="示例消息")
        + (node(text="发送") if include_send else "")
    )


def _dialog_xml(
    *, acknowledge: bool = True, duplicate_acknowledge: bool = False,
    acknowledge_label: str = "知道了", extra_button: bool = True,
) -> str:
    """构造带可点击确认按钮及可选歧义按钮的合成 BOSS 弹窗。"""
    buttons = node(text=acknowledge_label, clickable="true",
                   bounds="[700,1300][900,1400]") if acknowledge else ""
    if duplicate_acknowledge:
        buttons += node(text="我知道了", clickable="true", bounds="[700,1450][900,1550]")
    if extra_button:
        buttons += node(text="取消", clickable="true", bounds="[480,1300][680,1400]")
    return dialog_page(node(text="温馨提示") + buttons, resource_id="com.hpbr.bosszhipin:id/dialog_root")


def _chat_with_fraud_dialog_xml() -> str:
    """构造聊天 Activity 上覆盖求职防骗弹窗，并保留底层同名按钮。"""

    return (
        '<hierarchy>'
        '<node resource-id="com.hpbr.bosszhipin:id/chat_root">'
        '<node resource-id="com.hpbr.bosszhipin:id/tv_content_text" text="示例消息"/>'
        '<node text="知道了" clickable="true" bounds="[10,10][210,110]"/>'
        '</node>'
        '<node resource-id="com.hpbr.bosszhipin:id/dialog_root">'
        '<node text="求职防骗提醒"/>'
        '<node text="知道了" clickable="true" bounds="[700,1300][900,1400]"/>'
        '</node>'
        '</hierarchy>'
    )


def _inline_card_xml(*, with_dialog: bool = False) -> str:
    """构造聊天消息流内嵌双按钮卡片，可选叠加真实最外层提醒弹窗。"""

    card = (
        '<node resource-id="com.hpbr.bosszhipin:id/mRecycleView">'
        '<node class="android.widget.LinearLayout">'
        '<node class="android.widget.LinearLayout">'
        '<node resource-id="com.hpbr.bosszhipin:id/ll_card_view">'
        '<node resource-id="com.hpbr.bosszhipin:id/ll_more_button_view">'
        '<node resource-id="com.hpbr.bosszhipin:id/ll_two_button_view">'
        '<node class="android.widget.LinearLayout">'
        '<node resource-id="com.hpbr.bosszhipin:id/tv_dialog_btn_left" '
        'text="继续沟通" clickable="true" bounds="[100,900][500,1000]"/>'
        '<node resource-id="com.hpbr.bosszhipin:id/tv_dialog_btn_right" '
        'text="查看详情" clickable="true" bounds="[560,900][960,1000]"/>'
        '</node></node></node></node></node></node></node>'
    )
    chat = (
        '<node class="android.widget.EditText" clickable="true" '
        'resource-id="com.hpbr.bosszhipin:id/editText_with_scrollbar" '
        'bounds="[0,1500][900,1600]"/>'
        '<node resource-id="com.hpbr.bosszhipin:id/tv_content_text" text="示例消息"/>'
        + card
    )
    dialog = (
        '<node resource-id="com.hpbr.bosszhipin:id/dialog_root">'
        '<node text="温馨提示"/>'
        '<node text="知道了" clickable="true" bounds="[700,1300][900,1400]"/>'
        '<node text="取消" clickable="true" bounds="[480,1300][680,1400]"/>'
        "</node>"
    )
    return "<hierarchy>" + chat + (dialog if with_dialog else "") + "</hierarchy>"


def _shortcut_png(width: int = 1080, height: int = 2400) -> bytes:
    """构造带指定 IHDR 尺寸的合成 PNG 头，供证据尺寸守卫测试使用。"""

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + header


def _chat_shortcut_xml(
    *,
    top_label: str = "换微信",
    card_label: str | None = None,
    duplicate_top: bool = False,
    with_dialog: bool = False,
    dialog_cancel: bool = True,
    dialog_labels: tuple[str, ...] | None = None,
    contact: str = "示例联系人",
    company: str = "示例公司",
) -> str:
    """构造顶部工具栏入口、可选同名消息卡与可选确认弹窗的合成聊天页。"""

    top = (
        '<node clickable="true" bounds="[700,100][860,160]">'
        '<node clickable="false" bounds="[700,100][860,160]">'
        f'<node resource-id="com.hpbr.bosszhipin:id/mTextView" text="{top_label}" '
        'clickable="false" bounds="[700,100][860,160]"/>'
        "</node></node>"
    )
    if duplicate_top:
        top += (
            '<node clickable="true" bounds="[870,100][1030,160]">'
            '<node clickable="false" bounds="[870,100][1030,160]">'
            f'<node resource-id="com.hpbr.bosszhipin:id/mTextView" text="{top_label}" '
            'clickable="false" bounds="[870,100][1030,160]"/>'
            "</node></node>"
        )
    card = ""
    if card_label is not None:
        card = (
            '<node resource-id="com.hpbr.bosszhipin:id/mRecycleView">'
            '<node class="android.widget.LinearLayout">'
            '<node resource-id="com.hpbr.bosszhipin:id/ll_card_view">'
            '<node resource-id="com.hpbr.bosszhipin:id/ll_more_button_view">'
            '<node resource-id="com.hpbr.bosszhipin:id/ll_two_button_view">'
            '<node clickable="true" bounds="[100,900][500,1000]">'
            f'<node resource-id="com.hpbr.bosszhipin:id/mTextView" text="{card_label}" '
            'clickable="false" bounds="[100,900][500,1000]"/>'
            "</node></node></node></node></node></node>"
        )
    dialog = ""
    if with_dialog:
        labels = dialog_labels or (
            ("取消", "确认") if dialog_cancel else ("确认",)
        )
        buttons = ""
        for index, label in enumerate(labels):
            left = 100 + index * 400
            buttons += (
                f'<node text="{label}" clickable="true" '
                f'bounds="[{left},1300][{left + 300},1400]"/>'
            )
        dialog = (
            '<node resource-id="com.hpbr.bosszhipin:id/dialog_root">'
            '<node text="交换微信"/>' + buttons + "</node>"
        )
    return (
        "<hierarchy>"
        f'<node resource-id="com.hpbr.bosszhipin:id/chat_header_contact" text="{contact}"/>'
        f'<node resource-id="com.hpbr.bosszhipin:id/tv_sub_title" text="{company} · 招聘者"/>'
        + top
        + '<node class="android.widget.EditText" '
        'resource-id="com.hpbr.bosszhipin:id/editText_with_scrollbar" '
        'bounds="[0,1500][900,1600]"/>'
        + '<node resource-id="com.hpbr.bosszhipin:id/tv_content_text" text="示例消息"/>'
        + card
        + dialog
        + "</hierarchy>"
    )


def _inline_attachment_chat_xml(
    *,
    sent: bool = False,
    cards: int = 1,
    consent_label: str = "同意",
    consent_clickable: bool = True,
    duplicate_consent: bool = False,
    include_title: bool = True,
    contact: str = "示例联系人",
    company: str = "示例公司",
) -> str:
    """构造含顶部三入口与消息流内嵌附件简历请求卡的合成聊天页。"""

    label = (
        'resource-id="com.hpbr.bosszhipin:id/mTextView" '
        'enabled="true" visible-to-user="true"'
    )
    top = (
        f'<node {label} text="换电话" bounds="[0,100][100,200]"/>'
        f'<node {label} text="换微信" bounds="[100,100][200,200]"/>'
        f'<node {label} text="发简历" bounds="[200,100][300,200]"/>'
    )
    card = inline_attachment_consent_card(
        include_title=include_title, consent_label=consent_label,
        consent_clickable=consent_clickable, duplicate_consent=duplicate_consent,
    )
    cards_xml = card * cards if include_title else card
    sent_row = (
        '<node class="android.widget.TextView" '
        'text="对方已同意，您的附件简历已发送给对方" bounds="[100,1250][900,1320]"/>'
        if sent else ""
    )
    return (
        "<hierarchy>"
        f'<node resource-id="com.hpbr.bosszhipin:id/chat_header_contact" text="{contact}"/>'
        f'<node resource-id="com.hpbr.bosszhipin:id/chat_header_company" text="{company}"/>'
        + top
        + '<node resource-id="com.hpbr.bosszhipin:id/mRecycleView">'
        + cards_xml
        + sent_row
        + "</node>"
        + '<node class="android.widget.EditText" '
        'resource-id="com.hpbr.bosszhipin:id/editText_with_scrollbar" '
        'bounds="[0,1600][900,1700]"/>'
        "</hierarchy>"
    )


def _trace_device(
    log_dir: str,
    snapshots: list[tuple[str, str | None, str]],
) -> tuple[TraceContext, _FakeDevice]:
    """创建独立日志目录中的合成设备，确保测试不接触实机。"""

    trace = TraceContext.create("boss_test", log_dir=log_dir)
    return trace, _FakeDevice(trace, snapshots)


class BossNavigationBaselineTests(ClockTestCase):
    """覆盖 B0 公共合同的离线页面识别和日志关联。"""

    def test_inspect_page_classifies_detail_without_retaining_page_text(self) -> None:
        """真实详情 XML 返回稳定页面标记，正文不进入结果或 trace。"""

        snapshot = _replay_snapshot(self, "b1_open", "00753a73489757b6", "after")
        xml = snapshot[2]
        with device_context(_FakeDevice, [snapshot], name='boss_baseline') as (trace, device):
            page = BossActions(device).inspect_page(timeout_s=2.0)
            records = [
                json.loads(line)
                for line in Path(trace.log_path).read_text(encoding="utf-8").splitlines()
            ]

        self.assertEqual(page.kind, PageKind.JOB_DETAIL)
        self.assertEqual(page.markers, ("job_detail_marker",))
        self.assertEqual(device.parents, ["op-1", "op-1"])
        import xml.etree.ElementTree as ET

        description = next(
            node.get("text") for node in ET.fromstring(xml).iter()
            if node.get("resource-id", "").endswith("/tv_description")
        )
        self.assertTrue(description)
        self.assertTrue(description not in repr(page), "fixture=00753a73489757b6 reason=page_text_leak")
        self.assertTrue(description not in repr(records), "fixture=00753a73489757b6 reason=trace_text_leak")
        self.assertEqual(
            [record["operation"] for record in records if record["event"] == "start"],
            ["boss.inspect_page"],
        )

    def test_inspect_page_uses_chat_activity_and_bubbles_without_send_label(self) -> None:
        """真实聊天 XML 没有发送标签，仍通过 fake 前台与真实消息层级识别 CHAT。"""

        snapshot = _replay_snapshot(
            self, "unread_visual", "515b3de569226208", "capture",
            fallback_activity=".chat.single.activity.ChatRoomActivity",
        )
        import xml.etree.ElementTree as ET

        self.assertFalse(any(
            node.get("text") == "发送" for node in ET.fromstring(snapshot[2]).iter()
        ))
        with device_context(_FakeDevice, [snapshot], name='chat_activity') as (trace, device):
            page = BossActions(device).inspect_page(timeout_s=2.0)

        self.assertEqual(page.kind, PageKind.CHAT)
        self.assertEqual(page.markers, ("chat_activity",))

    def test_inline_dialog_card_stays_chat_and_hides_dialog_candidates(self) -> None:
        """真实聊天内嵌 ll_card_view/mPayCoverView 不产生弹窗候选。"""

        snapshot = _replay_snapshot(
            self, "unread_visual", "515b3de569226208", "capture",
            fallback_activity=".chat.single.activity.ChatRoomActivity",
        )
        xml = snapshot[2]
        self.assertIn("ll_card_view", xml)
        self.assertIn("mPayCoverView", xml)
        with device_context(_FakeDevice, [snapshot], name='chat_inline_card') as (trace, device):
            page = BossActions(device).inspect_page(timeout_s=2.0)

        self.assertEqual(page.kind, PageKind.CHAT)
        self.assertEqual(page.markers, ("chat_activity",))
        self.assertEqual(dialog_candidates(xml), ())
        # 语料中的卡片不含 dialog_*；原 fake 继续覆盖同名资源和真实外层弹窗的区别。
        synthetic = _inline_card_xml()
        from actions.boss.navigation import _classify_ui

        self.assertEqual(
            _classify_ui("com.hpbr.bosszhipin", snapshot[1], synthetic).kind, PageKind.CHAT,
        )
        self.assertEqual(dialog_candidates(synthetic), ())

    def test_inline_card_with_real_outer_dialog_stays_dialog(self) -> None:
        """内嵌卡片与真实最外层提醒并存时仍按弹窗识别。"""

        xml = _inline_card_xml(with_dialog=True)
        with device_context(_FakeDevice, [snapshot(xml, '.chat.single.activity.ChatRoomActivity')], name='chat_inline_card_dialog') as (trace, device):
            page = BossActions(device).inspect_page(timeout_s=2.0)

        self.assertEqual(page.kind, PageKind.DIALOG)
        self.assertEqual(page.markers, ("dialog_resource",))

    def test_inspect_page_classifies_supported_and_unknown_page_states(self) -> None:
        """对职位、消息、聊天、登录、弹窗和未知页逐一确认保守识别。"""

        cases = (
            (_jobs_xml(), PageKind.JOBS),
            (_messages_xml(), PageKind.MESSAGES),
            (_message_rows_xml(), PageKind.MESSAGES),
            (_chat_xml(), PageKind.CHAT),
            ('<hierarchy><node text="手机号登录"/></hierarchy>', PageKind.LOGIN),
            ('<hierarchy><node resource-id="com.app:id/dialog_root"/></hierarchy>', PageKind.DIALOG),
            ("<hierarchy><node text=\"未知页面\"/></hierarchy>", PageKind.UNKNOWN),
        )
        with tempfile.TemporaryDirectory() as log_dir:
            for index, (xml, expected) in enumerate(cases):
                with self.subTest(expected=expected):
                    trace = TraceContext.create(f"boss_page_{index}", log_dir=log_dir)
                    device = _FakeDevice(trace, [snapshot(xml)])
                    self.assertEqual(BossActions(device).inspect_page(timeout_s=2.0).kind, expected)

    def test_inspect_page_returns_external_frontend_unknown_without_ui_read(self) -> None:
        """其他应用始终作为未知页返回，且不会读取或猜测其内容。"""

        with device_context(_FakeDevice, [("com.android.settings", ".Settings", "<hierarchy />")], name='boss_test') as (trace, device):
            page = BossActions(device).inspect_page(timeout_s=2.0)

        self.assertEqual(page.kind, PageKind.UNKNOWN)
        self.assertEqual(page.markers, ("outside_boss",))
        self.assertEqual([call[0] for call in device.calls], ["foreground"])

    def test_invalid_ui_returns_structured_error_and_failed_trace(self) -> None:
        """XML损坏时抛出可关联错误且业务 trace 结束为 failed。"""

        with device_context(_FakeDevice, [snapshot("<hierarchy>")], name='boss_test') as (trace, device):
            with self.assertRaises(BossActionError) as raised:
                BossActions(device).inspect_page(timeout_s=2.0)
            records = [
                json.loads(line)
                for line in Path(trace.log_path).read_text(encoding="utf-8").splitlines()
            ]

        self.assertEqual(raised.exception.reason, "invalid_page")
        self.assertEqual(raised.exception.operation_id, "op-1")
        self.assertEqual(records[-1]["status"], "failed")
        self.assertFalse(raised.exception.effect_may_have_occurred)

    def test_enter_app_keeps_existing_boss_page_or_launches_once_and_rechecks(self) -> None:
        """已在 BOSS 时不重启；外部前台只启动一次并返回启动后的实际页。"""

        cases = (
            (
                [snapshot(_jobs_xml())],
                PageKind.JOBS,
                0,
            ),
            (
                [
                    ("com.android.settings", ".Settings", "<hierarchy />"),
                    snapshot(_chat_xml(), '.ChatActivity'),
                ],
                PageKind.CHAT,
                1,
            ),
        )
        with tempfile.TemporaryDirectory() as log_dir:
            for index, (snapshots, expected, launches) in enumerate(cases):
                with self.subTest(expected=expected):
                    trace = TraceContext.create(f"boss_enter_{index}", log_dir=log_dir)
                    device = _FakeDevice(trace, snapshots)
                    page = BossActions(device).enter_app(timeout_s=2.0)
                    self.assertEqual(page.kind, expected)
                    self.assertEqual(sum(call[0] == "launch_app" for call in device.calls), launches)

    def test_enter_app_reports_unconfirmed_launch_with_possible_effect(self) -> None:
        """启动命令完成但前台仍非 BOSS 时不伪装到达，并保留可能副作用。"""

        with device_context(_FakeDevice, [
                    ("com.android.settings", ".Settings", "<hierarchy />"),
                    ("com.android.settings", ".OtherActivity", "<hierarchy />"),
                ], name='boss_test') as (trace, device):
            with self.assertRaises(BossActionError) as raised:
                BossActions(device).enter_app(timeout_s=2.0)

        self.assertEqual(raised.exception.reason, "launch_not_confirmed")
        self.assertTrue(raised.exception.effect_may_have_occurred)

    def test_open_messages_uses_verified_bottom_tab_from_jobs_home_or_launcher(self) -> None:
        """职位页/主页从唯一当前消息 Tab 导航；外部桌面先启动一次，统一核验父操作。"""
        home = hierarchy(node(text="主页") + node(text="职位") + _navigation_labels())
        cases = (
            ("jobs", [snapshot(_jobs_xml()), snapshot(_messages_xml())], 0),
            ("home", [snapshot(home), snapshot(_messages_xml())], 0),
            ("launcher", [("com.miui.home", ".launcher.Launcher", "<hierarchy />"),
                          snapshot(home), snapshot(_messages_xml())], 1),
        )
        for case, snapshots, launches in cases:
            with self.subTest(case=case), device_context(_FakeDevice, snapshots) as (trace, device):
                page = BossActions(device).open_messages(timeout_s=2.0)
                self.assertEqual(page.kind, PageKind.MESSAGES)
                self.assertEqual(sum(call[0] == "tap" for call in device.calls), 1)
                self.assertEqual(sum(call[0] == "launch_app" for call in device.calls), launches)
                tap = next(call for call in device.calls if call[0] == "tap")
                self.assertEqual(tap[1:3], (450, 2300))
                self.assertEqual(set(device.parents), {"op-1"})

    def test_read_page_snapshot_returns_same_read_xml_without_logging_body(self) -> None:
        """快照仅做原识页读取，外部前台不 dump，trace 不包含 XML 正文。"""

        for package, expected in (("com.hpbr.bosszhipin", PageKind.MESSAGES),
                                  ("synthetic.other", PageKind.UNKNOWN)):
            with self.subTest(package=package), device_context(_FakeDevice, [(package, ".MainActivity", _messages_xml())], name='boss_test') as (trace, device):
                page, xml = BossActions(device).read_page_snapshot(timeout_s=2.0)
                self.assertEqual(page.kind, expected)
                self.assertEqual(xml, _messages_xml() if expected == PageKind.MESSAGES else None)
                self.assertEqual(device.dump_count, int(expected == PageKind.MESSAGES))
                self.assertEqual([c[0] for c in device.calls].count("foreground"), 1)
                self.assertNotIn("tap", [c[0] for c in device.calls])
                logged = Path(trace.log_path).read_text(encoding="utf-8")
                self.assertIn("boss.read_page_snapshot", logged)
                self.assertNotIn("发布了新职位", logged)
                ends = [
                    json.loads(line)
                    for line in logged.splitlines()
                    if json.loads(line).get("event") == "end"
                ]
                self.assertEqual(ends[-1]["result_summary"]["page_kind"], expected.value)

    def test_startup_transient_unknown_rereads_until_supported_page(self) -> None:
        """启动/进入后连续暂态 unknown 在预算内重读为 jobs/messages，不复用旧页。"""

        unknown = '<hierarchy><node text="加载中"/></hierarchy>'
        with patch.object(navigation, "_PAGE_POLL_INTERVAL_S", 0.001):
            with device_context(_SequencedReadDevice, [
                    snapshot(unknown), snapshot(unknown), snapshot(_jobs_xml()),
                ], name='boss_enter_transient') as (trace, device):
                page = BossActions(device).enter_app(timeout_s=2.0)
                self.assertEqual(page.kind, PageKind.JOBS)
                self.assertEqual(device.dump_count, 3)
                self.assertEqual([call[0] for call in device.calls].count("launch_app"), 0)
                self.assertEqual([call[0] for call in device.calls].count("tap"), 0)

            with device_context(_SequencedReadDevice, [
                    ("com.miui.home", ".launcher.Launcher", "<hierarchy />"),
                    snapshot(unknown),
                    snapshot(unknown),
                    snapshot(_jobs_xml()),
                    snapshot(_messages_xml()),
                ], name='boss_open_startup_transient') as (trace, device):
                page = BossActions(device).open_messages(timeout_s=3.0)
                self.assertEqual(page.kind, PageKind.MESSAGES)
                calls = [call[0] for call in device.calls]
                self.assertEqual(calls.count("launch_app"), 1)
                self.assertEqual(calls.count("tap"), 1)
                self.assertGreaterEqual(device.dump_count, 4)

    def test_open_messages_transient_unknown_variants_reach_messages_without_extra_tap(self) -> None:
        """启动瞬态 unknown 重读为消息页或职位页后只按需一次切换，不产生额外点击。"""

        unknown = '<hierarchy><node text="加载中"/></hierarchy>'
        cases = (
            ("unknown_then_messages", [snapshot(unknown), snapshot(_messages_xml())], 0, 2),
            (
                "unknown_then_jobs_then_messages",
                [snapshot(unknown), snapshot(_jobs_xml()), snapshot(_messages_xml())],
                1,
                3,
            ),
        )
        with patch.object(navigation, "_PAGE_POLL_INTERVAL_S", 0.001):
            for name, snapshots, expected_taps, expected_reads in cases:
                with self.subTest(case=name), device_context(
                    _SequencedReadDevice, snapshots, name=f"boss_open_transient_{name}",
                ) as (trace, device):
                    page = BossActions(device).open_messages(timeout_s=2.0)
                    self.assertEqual(page.kind, PageKind.MESSAGES)
                    calls = [call[0] for call in device.calls]
                    self.assertEqual(calls.count("tap"), expected_taps)
                    self.assertEqual(device.dump_count, expected_reads)
                    self.assertEqual(calls.count("launch_app"), 0)

    def test_open_messages_ignores_unknown_before_and_reads_fresh_evidence(self) -> None:
        """unknown before 快照不复用，重新读取并按最新页面重试导航。"""

        unknown = '<hierarchy><node text="加载中"/></hierarchy>'
        stale = (
            PageState(PageKind.UNKNOWN, "com.hpbr.bosszhipin", ".MainActivity"),
            unknown,
        )
        with patch.object(navigation, "_PAGE_POLL_INTERVAL_S", 0.001), \
                device_context(_SequencedReadDevice, [
                    snapshot(unknown), snapshot(_jobs_xml()), snapshot(_messages_xml()),
                ], name='boss_open_unknown_before') as (trace, device):
            page = BossActions(device).open_messages(timeout_s=2.0, before=stale)

            self.assertEqual(page.kind, PageKind.MESSAGES)
            self.assertEqual([call[0] for call in device.calls].count("tap"), 1)
            self.assertEqual(device.dump_count, 3)

    def test_persistent_unknown_until_budget_exhausted_still_unsupported_page(self) -> None:
        """持续 unknown 到预算耗尽仍按既有合同返回 unknown/unsupported_page。"""

        unknown = '<hierarchy><node text="加载中"/></hierarchy>'
        for action in ("enter_app", "open_messages"):
            with self.subTest(action=action), \
                    patch.object(navigation, "_PAGE_POLL_INTERVAL_S", 0.01), \
                    device_context(_SequencedReadDevice, [
                        snapshot(unknown),
                    ], name=f'boss_{action}_persistent') as (trace, device):
                actions = BossActions(device)
                if action == "enter_app":
                    page = actions.enter_app(timeout_s=1.0)
                    self.assertEqual(page.kind, PageKind.UNKNOWN)
                else:
                    with self.assertRaises(BossActionError) as raised:
                        actions.open_messages(timeout_s=1.0)
                    self.assertEqual(raised.exception.reason, "unsupported_page")
                    self.assertEqual(raised.exception.page.kind, PageKind.UNKNOWN)
                    self.assertTrue(raised.exception.effect_may_have_occurred)
                self.assertGreaterEqual(device.dump_count, 2)
                self.assertEqual([call[0] for call in device.calls].count("tap"), 0)

    def test_startup_login_dialog_and_non_boss_fail_without_polling_or_tapping(self) -> None:
        """登录页、真实弹窗与持续非 BOSS 前台仍直接按既有合同失败。"""

        with device_context(_SequencedReadDevice, [
                snapshot('<hierarchy><node text="手机号登录"/></hierarchy>'),
            ], name='boss_startup_login') as (trace, device):
            with self.assertRaises(BossActionError) as raised:
                BossActions(device).open_messages(timeout_s=2.0)
            self.assertEqual(raised.exception.reason, "unsupported_page")
            self.assertEqual(raised.exception.page.kind, PageKind.LOGIN)
            self.assertTrue(raised.exception.effect_may_have_occurred)
            self.assertEqual(device.dump_count, 1)
            self.assertEqual([call[0] for call in device.calls].count("tap"), 0)

        with device_context(_SequencedReadDevice, [
                snapshot(_dialog_xml()),
            ], name='boss_startup_dialog') as (trace, device):
            with self.assertRaises(BossActionError) as raised:
                BossActions(device).open_messages(timeout_s=2.0)
            self.assertEqual(raised.exception.reason, "unsupported_page")
            self.assertEqual(raised.exception.page.kind, PageKind.DIALOG)
            self.assertEqual(device.dump_count, 1)
            self.assertEqual([call[0] for call in device.calls].count("tap"), 0)

        with device_context(_SequencedReadDevice, [
                ("com.miui.home", ".launcher.Launcher", "<hierarchy />"),
                ("com.android.settings", ".Settings", "<hierarchy />"),
            ], name='boss_startup_non_boss') as (trace, device):
            with self.assertRaises(BossActionError) as raised:
                BossActions(device).open_messages(timeout_s=2.0)
            self.assertEqual(raised.exception.reason, "launch_not_confirmed")
            self.assertTrue(raised.exception.effect_may_have_occurred)
            self.assertEqual(device.dump_count, 0)
            self.assertEqual([call[0] for call in device.calls].count("tap"), 0)

    def test_open_messages_reuses_snapshot_or_falls_back_before_single_navigation(self) -> None:
        """前台和 Activity 一致才省略初读；缺失或失效时按新页面只导航一次。"""

        for case in ("fresh", "activity", "foreground_package", "snapshot_package",
                     "missing", "xml", "foreground_error"):
            with self.subTest(case=case), device_context(_FakeDevice, [
                    snapshot(_jobs_xml()),
                    snapshot(_messages_xml()),
                ], name='boss_test') as (trace, device):
                actions = BossActions(device)
                before = actions.read_page_snapshot(timeout_s=2.0)
                if case == "activity":
                    before = (navigation.replace(before[0], activity=".OldActivity"), before[1])
                elif case == "snapshot_package":
                    before = (navigation.replace(before[0], package="synthetic.other"), before[1])
                elif case == "xml":
                    before = (before[0], None)
                elif case == "missing":
                    before = None
                device.calls.clear()
                device.dump_count = 0
                fresh = ForegroundApp(actions.boss_package, ".MainActivity")
                foregrounds = [fresh] * 8
                if case == "foreground_package":
                    foregrounds[0] = ForegroundApp("synthetic.other", ".MainActivity")
                elif case == "foreground_error":
                    foregrounds[0] = DeviceError(operation="get_foreground_app", reason="synthetic")
                with patch.object(device, "get_foreground_app", side_effect=foregrounds) as foreground_read, \
                        patch.object(navigation, "_read_page", wraps=navigation._read_page) as reads:
                    page = actions.open_messages(timeout_s=2.0, before=before)
                self.assertEqual(page.kind, PageKind.MESSAGES)
                calls = [c[0] for c in device.calls]
                self.assertEqual(calls.count("tap"), 1)
                self.assertEqual(calls[:calls.index("tap")].count("dump_ui"), int(case != "fresh"))
                self.assertEqual(reads.call_count, 1 + int(case != "fresh"))
                self.assertEqual(foreground_read.call_count, 2 + int(case in {
                    "activity", "foreground_package", "foreground_error"}))


    def test_open_messages_stops_on_login_page_after_launch(self) -> None:
        """启动后落到登录页时保留现场，不点击消息位置或其它入口。"""

        with device_context(_FakeDevice, [
                    ("com.miui.home", ".launcher.Launcher", "<hierarchy />"),
                    snapshot('<hierarchy><node text="手机号登录"/></hierarchy>')                ], name='boss_test') as (trace, device):
            with self.assertRaises(BossActionError) as raised:
                BossActions(device).open_messages(timeout_s=2.0)

        self.assertEqual(raised.exception.reason, "unsupported_page")
        self.assertTrue(raised.exception.effect_may_have_occurred)
        self.assertEqual(sum(call[0] == "launch_app" for call in device.calls), 1)
        self.assertEqual(sum(call[0] == "tap" for call in device.calls), 0)


    def test_open_messages_stops_when_message_tab_is_ambiguous(self) -> None:
        """主页出现重复可点击消息入口时保留页面、不猜测点击目标。"""

        ambiguous_home = (
            '<hierarchy><node text="主页"/><node text="职位"/>'
            '<node text="消息" clickable="true" bounds="[0,2200][300,2400]"/>'
            '<node text="消息" clickable="true" bounds="[300,2200][600,2400]"/>'
            "</hierarchy>"
        )
        with device_context(_FakeDevice, [snapshot(ambiguous_home)], name='boss_test') as (trace, device):
            with self.assertRaises(BossActionError) as raised:
                BossActions(device).open_messages(timeout_s=2.0)

        self.assertEqual(raised.exception.reason, "target_ambiguous")
        self.assertFalse(raised.exception.effect_may_have_occurred)
        self.assertEqual(sum(call[0] == "tap" for call in device.calls), 0)

    def test_navigation_retries_tab_once_when_first_tap_is_swallowed(self) -> None:
        """真机偶发首次点击被过渡吞掉时，重新定位后只补一次导航点击。"""

        with device_context(_FakeDevice, [
                    snapshot(_jobs_xml()),
                    snapshot(_messages_xml()),
                ], name='boss_test') as (trace, device):
            device.swallow_first_tap = 1
            page = BossActions(device).open_messages(timeout_s=20.0)

        self.assertEqual(page.kind, PageKind.MESSAGES)
        self.assertEqual([call[0] for call in device.calls].count("tap"), 2)

    def test_open_messages_returns_from_chat_with_one_back_and_no_tab_tap(self) -> None:
        """真实聊天/消息列表层级由原 fake 驱动回退一次，确认列表后不再点击或回退。"""

        chat = _replay_snapshot(
            self, "unread_visual", "515b3de569226208", "capture",
            fallback_activity=".chat.single.activity.ChatRoomActivity",
        )
        listing = _replay_snapshot(self, "cleanup_delete", "d5c05195039c4760", "before")
        with device_context(_FakeDevice, [chat, listing], name='boss_test') as (trace, device):
            page = BossActions(device).open_messages(timeout_s=2.0)

        self.assertEqual(page.kind, PageKind.MESSAGES)
        self.assertEqual([call[0] for call in device.calls].count("press_key"), 1)
        self.assertEqual([call[0] for call in device.calls].count("tap"), 0)

    def test_open_jobs_supports_recommended_and_leaves_other_sources_unverified(self) -> None:
        """推荐保持独立，新通知无结果可识别，新Tab不冒充新职位入口。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("boss_recommended", log_dir=log_dir)
            device = _FakeDevice(
                trace,
                [
                    snapshot(_messages_xml()),
                    snapshot(_jobs_xml()),
                ],
            )
            page = BossActions(device).open_jobs(JobsSource.RECOMMENDED, timeout_s=2.0)
            self.assertEqual(page.kind, PageKind.JOBS)
            self.assertEqual(page.source, JobsSource.RECOMMENDED)

            trace, no_notice = _trace_device(
                log_dir,
                [snapshot(_messages_xml())],
            )
            page = BossActions(no_notice).open_jobs(JobsSource.NEW_NOTICE, timeout_s=2.0)
            self.assertEqual(page.kind, PageKind.MESSAGES)
            self.assertIn("no_notification", page.markers)
            self.assertEqual([call[0] for call in no_notice.calls].count("swipe"), 2)
            self.assertFalse(any(call[0] in ("tap", "press_key") for call in no_notice.calls))

            trace, unsupported = _trace_device(
                log_dir,
                [snapshot(_messages_xml())],
            )
            with self.assertRaises(BossActionError) as raised:
                BossActions(unsupported).open_jobs(JobsSource.NEW_TAB, timeout_s=2.0)
            self.assertEqual(raised.exception.reason, "source_unverified")
            self.assertFalse(any(call[0] in ("tap", "press_key", "swipe") for call in unsupported.calls))

    def test_open_jobs_follows_system_notification_to_verified_new_jobs_list(self) -> None:
        """仅从唯一新职位系统通知打开并核验实际新职位列表来源。"""

        messages = (
            '<hierarchy><node text="全部"/><node text="未读"/><node text="已读"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/recyclerView" scrollable="true" '
            'bounds="[0,300][1080,2100]">'
            '<node resource-id="com.hpbr.bosszhipin:id/system_notification_item" '
            'kind="system" clickable="true" bounds="[0,500][1080,800]">'
            '<node text="发布了新职位" bounds="[50,530][700,620]"/>'
            '</node></node></hierarchy>'
        )
        jobs = (
            '<hierarchy><node text="新职位"/><node resource-id="com.hpbr.bosszhipin:id/rv_list" '
            'bounds="[0,200][1080,2200]">'
            '<node resource-id="com.hpbr.bosszhipin:id/view_job_card" clickable="true" '
            'bounds="[0,300][1080,700]">'
            '<node resource-id="com.hpbr.bosszhipin:id/tv_position_name" text="后端工程师"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/tv_company_name" text="示例公司"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/tv_salary_statue" text="20-30K"/>'
            '</node></node></hierarchy>'
        )
        with device_context(_FakeDevice, [
                    snapshot(messages),
                    snapshot(jobs),
                ], name='boss_test') as (trace, device):
            page = BossActions(device).open_jobs(JobsSource.NEW_NOTICE, timeout_s=2.0)

        self.assertEqual(page.kind, PageKind.JOBS)
        self.assertEqual(page.source, JobsSource.NEW_NOTICE)
        self.assertEqual([call[0] for call in device.calls].count("tap"), 1)
        self.assertFalse(any(call[0] == "swipe" for call in device.calls))

    def test_open_jobs_from_recommended_home_and_external_app_uses_notification_route(self) -> None:
        """从推荐、应用主入口和外部应用进入消息通知，再确认新职位列表。"""

        notification = (
            '<hierarchy><node text="全部"/><node text="未读"/><node text="已读"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/recyclerView" scrollable="true" '
            'bounds="[0,300][1080,2100]">'
            '<node resource-id="com.hpbr.bosszhipin:id/system_notification_item" '
            'kind="system" clickable="true" bounds="[0,500][1080,800]">'
            '<node text="发布了新职位" bounds="[50,530][700,620]"/>'
            '</node></node></hierarchy>'
        )
        new_jobs = (
            '<hierarchy><node text="新职位"/><node resource-id="com.hpbr.bosszhipin:id/rv_list" '
            'scrollable="true" bounds="[0,200][1080,2200]">'
            '<node resource-id="com.hpbr.bosszhipin:id/view_job_card" clickable="true" '
            'bounds="[0,300][1080,700]">'
            '<node resource-id="com.hpbr.bosszhipin:id/tv_position_name" text="后端工程师"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/tv_company_name" text="示例公司"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/tv_salary_statue" text="20-30K"/>'
            '</node></node></hierarchy>'
        )
        cases = (
            [snapshot(_jobs_xml()),
             snapshot(notification),
             snapshot(new_jobs)],
            [snapshot("<hierarchy><node text=\"主页\"/>" + _navigation_labels() + "</hierarchy>"),
             snapshot(notification),
             snapshot(new_jobs)],
            [snapshot(_detail_xml(), '.DetailActivity'),
             snapshot(notification),
             snapshot(new_jobs)],
            [snapshot(_chat_xml(), '.chat.single.activity.ChatRoomActivity'),
             snapshot(notification),
             snapshot(new_jobs)],
            [("com.android.launcher", ".Launcher", "<hierarchy />"),
             snapshot(_jobs_xml()),
             snapshot(notification),
             snapshot(new_jobs)],
        )
        with tempfile.TemporaryDirectory() as log_dir:
            for index, snapshots in enumerate(cases):
                with self.subTest(index=index):
                    trace, device = _trace_device(log_dir, snapshots)
                    page = BossActions(device).open_jobs(JobsSource.NEW_NOTICE, timeout_s=10.0)
                    self.assertEqual(page.kind, PageKind.JOBS)
                    self.assertEqual(page.source, JobsSource.NEW_NOTICE)
                    names = [call[0] for call in device.calls]
                    self.assertIn("tap", names)
                    if index == len(cases) - 1:
                        self.assertIn("launch_app", names)

    def test_return_to_supported_lists_relocates_and_checks_each_page(self) -> None:
        """从详情返回消息或从消息进入职位时逐页重读并定位目标列表。"""

        with tempfile.TemporaryDirectory() as log_dir:
            cases = (
                (
                    NavigationTarget.MESSAGES,
                    [
                        snapshot(_detail_xml(), '.DetailActivity'),
                        snapshot(_jobs_xml()),
                        snapshot(_messages_xml()),
                    ],
                    PageKind.MESSAGES,
                    1,
                    3,
                    1,
                ),
                (
                    NavigationTarget.JOBS,
                    [
                        snapshot(_messages_xml()),
                        snapshot(_jobs_xml()),
                    ],
                    PageKind.JOBS,
                    0,
                    2,
                    1,
                ),
                (
                    NavigationTarget.JOBS,
                    [
                        snapshot(_chat_xml(), '.chat.single.activity.ChatRoomActivity'),
                        snapshot(_jobs_xml()),
                    ],
                    PageKind.JOBS,
                    1,
                    2,
                    0,
                ),
            )
            for target, snapshots, expected, expected_backs, expected_reads, expected_taps in cases:
                with self.subTest(target=target):
                    trace, device = _trace_device(log_dir, snapshots)
                    page = BossActions(device).return_to(target, timeout_s=2.0)
                    self.assertEqual(page.kind, expected)
                    self.assertEqual([call[0] for call in device.calls].count("press_key"), expected_backs)
                    self.assertEqual([call[0] for call in device.calls].count("tap"), expected_taps)
                    self.assertEqual(device.dump_count, expected_reads)
                    self.assertEqual(set(device.parents), {"op-1"})

    def test_return_to_messages_uses_unique_header_back_and_excludes_message_flow(self) -> None:
        """同屏消息流内的 iv_back 不参与定位；头返回一次后到列表即停止。"""

        button = ('<node resource-id="com.hpbr.bosszhipin:id/iv_back" clickable="true" '
                  'bounds="[33,125][132,235]"/>')
        for flow in ("", "mRecycleView", "recyclerView", "ll_card_view"):
            with self.subTest(flow=flow), tempfile.TemporaryDirectory() as log_dir:
                content = _chat_xml().replace("</hierarchy>", button + (
                    f'<node resource-id="com.hpbr.bosszhipin:id/{flow}">{button}</node>'
                    if flow else ""
                ) + "</hierarchy>")
                trace, device = _trace_device(log_dir, [
                    snapshot(content, '.chat.single.activity.ChatRoomActivity'),
                    snapshot(_messages_xml()),
                ])
                page = BossActions(device).return_to("messages", timeout_s=5.0)
                self.assertEqual(page.kind, PageKind.MESSAGES)
                self.assertEqual([call[1:3] for call in device.calls if call[0] == "tap"], [(82, 180)])
                self.assertFalse(any(call[0] == "press_key" for call in device.calls))
                self.assertEqual(device.dump_count, 2)
                self.assertEqual(set(device.parents), {"op-1"})

    def test_return_to_reuses_fresh_chat_snapshot_and_returns_xml(self) -> None:
        """传入同页聊天快照时跳过初读整页，返回列表最终 XML 供紧邻列表读取复用。"""

        button = ('<node resource-id="com.hpbr.bosszhipin:id/iv_back" clickable="true" '
                  'bounds="[33,125][132,235]"/>')
        chat = _chat_xml().replace("</hierarchy>", button + "</hierarchy>")
        activity = ".chat.single.activity.ChatRoomActivity"
        chat_page = PageState(PageKind.CHAT, "com.hpbr.bosszhipin", activity)
        with tempfile.TemporaryDirectory() as log_dir:
            trace, device = _trace_device(log_dir, [
                snapshot(chat, activity),
                snapshot(_messages_xml()),
            ])
            page, xml = BossActions(device).return_to_snapshot(
                "messages", timeout_s=5.0, before=(chat_page, chat),
            )

        self.assertEqual(page.kind, PageKind.MESSAGES)
        self.assertIn("全部", xml or "")
        self.assertEqual(device.dump_count, 1)
        self.assertEqual(len([c for c in device.calls if c[0] == "tap"]), 1)
        self.assertEqual(len([c for c in device.calls if c[0] == "foreground"]), 2)

    def test_return_to_before_guards_fall_back_to_full_read(self) -> None:
        """证据缺失、页面/前台/Activity/XML 不符或分类不同都回退完整读取。"""

        button = ('<node resource-id="com.hpbr.bosszhipin:id/iv_back" clickable="true" '
                  'bounds="[33,125][132,235]"/>')
        chat = _chat_xml().replace("</hierarchy>", button + "</hierarchy>")
        activity = ".chat.single.activity.ChatRoomActivity"
        chat_page = PageState(PageKind.CHAT, "com.hpbr.bosszhipin", activity)
        cases = (
            ("activity", (replace(chat_page, activity=".OldChatActivity"), chat), None),
            ("page_kind", (PageState(PageKind.JOBS, "com.hpbr.bosszhipin", activity), chat), None),
            ("corrupt_xml", (chat_page, "<hierarchy>"), None),
            ("classify_mismatch",
             (PageState(PageKind.MESSAGES, "com.hpbr.bosszhipin", activity), chat), None),
            ("foreground_mismatch", (chat_page, chat), [
                ForegroundApp("com.other", activity),
                ForegroundApp("com.hpbr.bosszhipin", activity),
                ForegroundApp("com.hpbr.bosszhipin", ".MainActivity"),
            ]),
        )
        with tempfile.TemporaryDirectory() as log_dir:
            for name, before, foregrounds in cases:
                with self.subTest(case=name):
                    trace, device = _trace_device(log_dir, [
                        snapshot(chat, activity),
                        snapshot(_messages_xml()),
                    ])
                    actions = BossActions(device)
                    if foregrounds is None:
                        page = actions.return_to("messages", timeout_s=5.0, before=before)
                    else:
                        with patch.object(
                                device, "get_foreground_app", side_effect=foregrounds):
                            page = actions.return_to(
                                "messages", timeout_s=5.0, before=before)
                    self.assertEqual(page.kind, PageKind.MESSAGES)
                    self.assertEqual(device.dump_count, 2)
                    self.assertEqual(len([c for c in device.calls if c[0] == "tap"]), 1)

    def test_return_to_messages_falls_back_when_header_back_is_unusable(self) -> None:
        """缺失、重复、隐藏、禁用、非可点击或无效边界均回退一次 BACK。"""

        button = ('<node resource-id="com.hpbr.bosszhipin:id/iv_back" clickable="true" '
                  'bounds="[33,125][132,235]"/>')
        cases = (
            "", button * 2, button.replace('clickable="true"', 'clickable="false"'),
            button.replace('/>', ' visible-to-user="false"/>'),
            button.replace('/>', ' enabled="false"/>'),
            '<node visible-to-user="false">' + button + '</node>',
            button.replace("[33,125][132,235]", "[33,125][33,235]"),
            button.replace("[33,125][132,235]", "[-33,125][132,235]"),
            button.replace("[33,125][132,235]", "bad-bounds"),
            button.replace("[33,125][132,235]", "[2000,125][2100,235]"),
            '<node resource-id="com.hpbr.bosszhipin:id/mRecycleView">' + button + '</node>',
        )
        for index, header in enumerate(cases):
            with self.subTest(case=index), device_context(_FakeDevice, [
                    snapshot(_chat_xml().replace("</hierarchy>", header + "</hierarchy>"), '.chat.single.activity.ChatRoomActivity'),
                    snapshot(_messages_xml()),
                ], name='boss_test') as (trace, device):
                page = BossActions(device).return_to("messages", timeout_s=5.0)
                self.assertEqual(page.kind, PageKind.MESSAGES)
                self.assertEqual([call[1] for call in device.calls if call[0] == "press_key"], [DeviceKey.BACK])
                self.assertFalse(any(call[0] == "tap" for call in device.calls))
                self.assertEqual(device.dump_count, 2)
        for xml in (None, "", "<hierarchy>"):
            with self.subTest(xml=xml), tempfile.TemporaryDirectory() as log_dir:
                self.assertIsNone(navigation._chat_back_point(xml))
                trace, device = _trace_device(log_dir, [
                    snapshot(_messages_xml()),
                ])
                chat = navigation._classify_ui("com.hpbr.bosszhipin", ".ChatRoomActivity", _chat_xml())
                listing = navigation._classify_ui("com.hpbr.bosszhipin", ".MainActivity", _messages_xml())
                with patch.object(navigation, "_read_page", side_effect=[
                    (chat, xml), (listing, _messages_xml()),
                ]) as read:
                    page = BossActions(device).return_to("messages", timeout_s=5.0)
                self.assertEqual(page.kind, PageKind.MESSAGES)
                self.assertEqual(read.call_count, 2)
                self.assertEqual([call[0] for call in device.calls], ["press_key"])

    def test_return_to_messages_never_replays_lost_header_tap(self) -> None:
        """慢读屏后仍为聊天时头返回只点一次，复用该读页直接 BACK。"""

        content = _chat_xml().replace("</hierarchy>",
            '<node resource-id="com.hpbr.bosszhipin:id/iv_back" clickable="true" '
            'bounds="[33,125][132,235]"/></hierarchy>')
        with device_context(_FakeDevice, [
                snapshot(content, '.chat.single.activity.ChatRoomActivity'),
                snapshot(_messages_xml()),
            ], name='boss_test') as (trace, device):
            device.advance_on_tap = False
            clock = [0.0]
            original_dump = device.dump_ui

            def slow_dump(**kwargs: object) -> str:
                """模拟每次 dump 超过两秒，使点击后等待窗口只需一次读页。"""

                clock[0] += 2.1
                return original_dump(**kwargs)

            with (patch.object(device, "dump_ui", side_effect=slow_dump),
                  patch("actions.boss.navigation.time.monotonic", side_effect=lambda: clock[0]),
                  patch.object(navigation, "_read_after_effect", wraps=navigation._read_after_effect) as after):
                page = BossActions(device).return_to("messages", timeout_s=30.0)
            self.assertEqual(page.kind, PageKind.MESSAGES)
            self.assertEqual([call[0] for call in device.calls].count("tap"), 1)
            self.assertEqual([call[0] for call in device.calls].count("press_key"), 1)
            self.assertEqual(device.dump_count, 3)
            self.assertEqual([call.kwargs["wait_s"] for call in after.call_args_list], [2.0, 2.0])

    def test_header_back_landing_uses_existing_page_navigation_contract(self) -> None:
        """头返回落到其它页面时沿用列表入口或结构错误，保留点击事实。"""

        content = _chat_xml().replace("</hierarchy>",
            '<node resource-id="com.hpbr.bosszhipin:id/iv_back" clickable="true" '
            'bounds="[33,125][132,235]"/></hierarchy>')
        cases = (
            ("com.hpbr.bosszhipin", ".MainActivity", _jobs_xml(), None),
            ("com.hpbr.bosszhipin", ".OtherActivity", "<hierarchy/>", "unsupported_page"),
            ("com.hpbr.bosszhipin", ".LoginActivity", '<hierarchy><node text="手机号登录"/></hierarchy>', "unsupported_page"),
            ("com.hpbr.bosszhipin", ".OtherActivity", _dialog_xml(), "unsupported_page"),
            ("com.android.launcher", ".HomeActivity", "<hierarchy/>", "navigation_wrong_page"),
        )
        for package, activity, xml, reason in cases:
            with self.subTest(reason=reason, activity=activity), device_context(_FakeDevice, [
                    snapshot(content, '.chat.single.activity.ChatRoomActivity'),
                    (package, activity, xml),
                    snapshot(_messages_xml()),
                ], name='boss_test') as (trace, device):
                if reason is None:
                    self.assertEqual(BossActions(device).return_to("messages", timeout_s=5.0).kind,
                                     PageKind.MESSAGES)
                else:
                    with self.assertRaises(BossActionError) as raised:
                        BossActions(device).return_to("messages", timeout_s=5.0)
                    self.assertEqual(raised.exception.reason, reason)
                    self.assertTrue(raised.exception.effect_may_have_occurred)
                    self.assertEqual(raised.exception.page.package, package)
                self.assertEqual([call[0] for call in device.calls].count("tap"), 2 if reason is None else 1)
                self.assertFalse(any(call[0] == "press_key" for call in device.calls))
                self.assertEqual(device.dump_count, (3 if reason is None else 2) - int(package != "com.hpbr.bosszhipin"))

    def test_back_loop_reuses_each_post_back_read_and_keeps_attempt_limit(self) -> None:
        """相同页面只复用按键后读取；成功、四次失败与零预算次数保持原合同。"""

        chat = snapshot(_chat_xml(), '.chat.single.activity.ChatRoomActivity')
        listing = snapshot(_messages_xml())
        page = navigation._classify_ui(*chat)
        for reuse in (False, True):
            for limit, changed in ((4, True), (4, False), (0, False)):
                with self.subTest(reuse=reuse, limit=limit, changed=changed), device_context(_FakeDevice, [chat, chat, listing] if changed else [chat], name='boss_test') as (trace, device):
                    actions = BossActions(device)

                    def read_once(*args: object, **kwargs: object) -> tuple:
                        """固定每个两秒窗口只读一次，独立验证 BACK 循环的设备调用。"""

                        self.assertEqual(kwargs.pop("wait_s"), 2.0)
                        self.assertEqual(kwargs.pop("previous_page"), page)
                        return navigation._read_page(*args, **kwargs)

                    with patch.object(navigation, "_read_after_effect", side_effect=read_once) as after:
                        kwargs = dict(deadline=navigation.time.monotonic() + 30.0,
                                      operation_id="back-test", max_attempts=limit,
                                      current_page=page if reuse else None, ui_xml=chat[2])
                        if changed:
                            result, xml, used = navigation._back_until_changed(actions, page, **kwargs)
                            self.assertEqual((result.kind, xml, used), (PageKind.MESSAGES, listing[2], 2))
                        else:
                            with self.assertRaises(BossActionError) as raised:
                                navigation._back_until_changed(actions, page, **kwargs)
                            self.assertEqual(raised.exception.reason, "navigation_not_confirmed")
                            self.assertTrue(raised.exception.effect_may_have_occurred)
                            self.assertEqual(raised.exception.page, page)
                    presses = 2 if changed else limit
                    self.assertEqual([call[0] for call in device.calls].count("press_key"), presses)
                    self.assertEqual(after.call_count, presses)
                    self.assertEqual(device.dump_count, presses + int(not reuse and limit > 0))

    def test_back_loop_retains_effect_when_budget_expires_before_next_back(self) -> None:
        """首次 BACK 前耗尽预算零按键；前一次 BACK 后耗尽仍标记可能有副作用。"""

        chat = snapshot(_chat_xml(), '.chat.single.activity.ChatRoomActivity')
        page = navigation._classify_ui(*chat)
        for expired in (False, True):
            with self.subTest(expired=expired), device_context(_FakeDevice, [chat], name='boss_test') as (trace, device):
                clock = [3.0 if expired else 0.0]

                def after_back(*args: object, **kwargs: object) -> tuple:
                    """模拟一次未变页面的读页耗尽总预算。"""

                    clock[0] = 3.0
                    return page, chat[2]

                with (patch("actions.boss.navigation.time.monotonic", side_effect=lambda: clock[0]),
                      patch.object(navigation, "_read_after_effect", side_effect=after_back),
                      self.assertRaises(BossActionError) as raised):
                    navigation._back_until_changed(
                        BossActions(device), page, deadline=2.0, operation_id="back-budget",
                        max_attempts=4, current_page=page, ui_xml=chat[2],
                    )
                self.assertEqual(raised.exception.reason, "timeout")
                self.assertEqual(raised.exception.effect_may_have_occurred, not expired)
                self.assertEqual([call[0] for call in device.calls].count("press_key"), int(not expired))
                self.assertEqual(device.dump_count, 0)

    def test_open_list_entries_keep_initial_back_check_without_header_tap(self) -> None:
        """open_messages/open_jobs 的正常单次 BACK 路径仍有三次读页，不点击头返回。"""

        content = _chat_xml().replace("</hierarchy>",
            '<node resource-id="com.hpbr.bosszhipin:id/iv_back" clickable="true" '
            'bounds="[33,125][132,235]"/></hierarchy>')
        for target in (PageKind.MESSAGES, PageKind.JOBS):
            with self.subTest(target=target), device_context(_FakeDevice, [
                    snapshot(content, '.chat.single.activity.ChatRoomActivity'),
                    snapshot(_messages_xml() if target == PageKind.MESSAGES else _jobs_xml()),
                ], name='boss_test') as (trace, device):
                actions = BossActions(device)
                page = (actions.open_messages(timeout_s=5.0) if target == PageKind.MESSAGES
                        else actions.open_jobs(JobsSource.RECOMMENDED, timeout_s=5.0))
                self.assertEqual(page.kind, target)
                self.assertEqual(device.dump_count, 3)
                self.assertEqual([call[0] for call in device.calls].count("press_key"), 1)
                self.assertFalse(any(call[0] == "tap" for call in device.calls))

    def test_navigation_stops_before_ambiguous_target_or_after_one_failed_transition(self) -> None:
        """入口坐标不唯一时不点击；已点击但页面未变时标未知且不盲重试。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace, ambiguous = _trace_device(
                log_dir,
                [
                    snapshot(_messages_xml(duplicate_jobs=True))
                ],
            )
            with self.assertRaises(BossActionError) as raised:
                BossActions(ambiguous).open_jobs(JobsSource.RECOMMENDED, timeout_s=2.0)
            self.assertEqual(raised.exception.reason, "target_ambiguous")
            self.assertFalse(raised.exception.effect_may_have_occurred)
            self.assertEqual([call[0] for call in ambiguous.calls].count("tap"), 0)

            trace, unchanged = _trace_device(
                log_dir,
                [
                    snapshot(_messages_xml()),
                    snapshot(_messages_xml()),
                ],
            )
            unchanged.advance_on_tap = False
            with self.assertRaises(BossActionError) as raised:
                BossActions(unchanged).open_jobs(JobsSource.RECOMMENDED, timeout_s=0.02)
            self.assertEqual(raised.exception.reason, "timeout")
            self.assertTrue(raised.exception.effect_may_have_occurred)
            self.assertEqual([call[0] for call in unchanged.calls].count("tap"), 1)

    def test_navigation_budget_expires_before_device_read_is_dispatched(self) -> None:
        """耗尽共享预算后不继续读取UI或派发设备动作。"""

        with device_context(_FakeDevice, [snapshot(_jobs_xml())], name='boss_test') as (trace, device):
            with (
                patch("actions.boss.actions.time.monotonic", side_effect=(1.0, 3.0, 3.0)),
                self.assertRaises(BossActionError) as raised,
            ):
                BossActions(device).inspect_page(timeout_s=1.0)

        self.assertEqual(raised.exception.reason, "timeout")
        self.assertEqual(device.calls, [])

    def test_failure_after_tap_retains_effect_and_device_operation_id(self) -> None:
        """Tab 与头返回点击后读取失败均保留未知效果、原页面和底层操作 ID。"""

        content = _chat_xml().replace("</hierarchy>",
            '<node resource-id="com.hpbr.bosszhipin:id/iv_back" clickable="true" '
            'bounds="[33,125][132,235]"/></hierarchy>')
        for header in (False, True):
            with self.subTest(header=header), device_context(_FakeDevice, [
                    ("com.hpbr.bosszhipin", ".ChatRoomActivity" if header else ".MainActivity",
                     content if header else _jobs_xml()),
                    snapshot(_messages_xml()),
                ], name='boss_test') as (trace, device):
                device.dump_error_at = 2
                device.dump_error = DeviceError(
                    operation="dump_ui", reason="command_failed", operation_id="device-op-9",
                )
                with self.assertRaises(BossActionError) as raised:
                    actions = BossActions(device)
                    if header:
                        actions.return_to("messages", timeout_s=2.0)
                    else:
                        actions.open_messages(timeout_s=2.0)
                self.assertTrue(raised.exception.effect_may_have_occurred)
                self.assertEqual(raised.exception.device_operation_id, "device-op-9")
                self.assertEqual(raised.exception.page.kind, PageKind.CHAT if header else PageKind.JOBS)
                self.assertEqual(device.dump_count, 2)
                self.assertEqual([call[0] for call in device.calls].count("tap"), 1)
                self.assertFalse(any(call[0] == "press_key" for call in device.calls))

    def test_invalid_source_or_target_is_rejected_before_device_reads(self) -> None:
        """无效来源和返回目标在读取页面前拒绝，避免产生设备副作用。"""

        with device_context(_FakeDevice, [snapshot(_jobs_xml())], name='boss_test') as (trace, device):
            actions = BossActions(device)
            for call in (
                lambda: actions.open_jobs("invented", timeout_s=2.0),
                lambda: actions.return_to("chat", timeout_s=2.0),
            ):
                with self.subTest(call=call), self.assertRaises(ValueError):
                    call()

        self.assertEqual(device.calls, [])


class BossRecoveryEvidenceTests(ClockTestCase):
    """覆盖恢复设计所需的配对 UI 证据与单步弹窗确认动作。"""

    def test_capture_pairs_fresh_page_xml_screenshot_and_stable_candidates(self) -> None:
        """一次取证同时返回页面、原始 XML、截图和可复现的唯一候选。"""

        with device_context(_FakeDevice, [snapshot(_dialog_xml())], name='boss_test') as (trace, device):
            actions = BossActions(device)
            evidence = actions.capture_recovery_evidence(timeout_s=2.0)
            repeated = actions.capture_recovery_evidence(timeout_s=2.0)
            log_text = Path(trace.log_path).read_text(encoding="utf-8")

        self.assertEqual(evidence.page.kind, PageKind.DIALOG)
        self.assertEqual(evidence.ui_xml, _dialog_xml())
        self.assertEqual(evidence.screenshot, device.screenshot_bytes)
        ids = [candidate.candidate_id for candidate in evidence.candidates]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(ids, [candidate.candidate_id for candidate in repeated.candidates])
        self.assertTrue(
            all(
                len(candidate.candidate_id) <= 32
                and re.fullmatch(r"[a-z][a-z0-9_]*", candidate.candidate_id)
                for candidate in evidence.candidates
            )
        )
        self.assertFalse(any(candidate.ambiguous for candidate in evidence.candidates))
        self.assertTrue(all(candidate.bounds[0] < candidate.bounds[2] for candidate in evidence.candidates))
        acknowledge = [
            candidate for candidate in evidence.candidates if candidate.label == "知道了"
        ]
        self.assertEqual(len(acknowledge), 1)
        self.assertNotIn(_dialog_xml(), log_text)
        self.assertNotIn("synthetic-evidence", log_text)
        self.assertEqual(
            sum(call[0] == "screenshot" for call in device.calls), 2
        )
        self.assertIn('"operation": "boss.capture_recovery_evidence"', log_text)

    def test_acknowledge_dialog_taps_matching_candidate_once_and_rereads_page(self) -> None:
        """唯一匹配的“知道了”候选点击一次，并返回重读后的实际页面。"""

        with device_context(_FakeDevice, [
                    snapshot(_dialog_xml()),
                    snapshot(_jobs_xml()),
                ], name='boss_test') as (trace, device):
            actions = BossActions(device)
            evidence = actions.capture_recovery_evidence(timeout_s=2.0)
            candidate = next(
                item for item in evidence.candidates if item.label == "知道了"
            )
            result = actions.acknowledge_dialog(candidate.candidate_id, timeout_s=5.0)

        self.assertEqual(result.candidate_id, candidate.candidate_id)
        self.assertEqual(result.page.kind, PageKind.JOBS)
        taps = [call for call in device.calls if call[0] == "tap"]
        self.assertEqual(len(taps), 1)
        self.assertEqual(taps[0][1:3], (800, 1350))

    def test_acknowledge_dialog_rejects_stale_unsupported_and_non_dialog_before_tap(self) -> None:
        """陈旧候选、取消标签及非弹窗页面均返回结构化错误、零点击。"""
        cases = (
            ("stale", _dialog_xml(), "cand_does_not_exist", "candidate_stale"),
            ("unsupported", _dialog_xml(), None, "candidate_unsupported"),
            ("non_dialog", _jobs_xml(), "cand_anything", "not_dialog_page"),
        )
        for case, xml, candidate_id, reason in cases:
            with self.subTest(case=case), device_context(_FakeDevice, [snapshot(xml)]) as (trace, device):
                actions = BossActions(device)
                if candidate_id is None:
                    evidence = actions.capture_recovery_evidence(timeout_s=2.0)
                    candidate_id = next(item.candidate_id for item in evidence.candidates if item.label == "取消")
                with self.assertRaises(BossActionError) as raised:
                    actions.acknowledge_dialog(candidate_id, timeout_s=2.0)
                self.assertEqual(raised.exception.reason, reason)
                self.assertEqual([call[0] for call in device.calls].count("tap"), 0)

    def test_acknowledge_dialog_rejects_ambiguous_confirmation_before_tap(self) -> None:
        """新鲜 UI 中存在两个确认候选时拒绝点击，避免误确认。"""

        with device_context(_FakeDevice, [
                    snapshot(_dialog_xml(duplicate_acknowledge=True))
                ], name='boss_test') as (trace, device):
            actions = BossActions(device)
            evidence = actions.capture_recovery_evidence(timeout_s=2.0)
            acknowledgments = [
                item for item in evidence.candidates
                if item.label in ("知道了", "我知道了")
            ]
            self.assertEqual(len(acknowledgments), 2)
            with self.assertRaises(BossActionError) as raised:
                actions.acknowledge_dialog(
                    acknowledgments[0].candidate_id, timeout_s=2.0
                )
            self.assertEqual(raised.exception.reason, "candidate_ambiguous")
            self.assertEqual([call[0] for call in device.calls].count("tap"), 0)

    def test_acknowledge_dialog_preserves_uncertainty_when_post_tap_read_fails(self) -> None:
        """点击后页面无法重读时保留可能副作用和设备错误关联，不重放点击。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace, reference = _trace_device(
                log_dir,
                [snapshot(_dialog_xml())],
            )
            evidence = BossActions(reference).capture_recovery_evidence(timeout_s=2.0)
            candidate = next(
                item for item in evidence.candidates if item.label == "知道了"
            )

            trace, device = _trace_device(
                log_dir,
                [
                    snapshot(_dialog_xml()),
                    snapshot(_jobs_xml()),
                ],
            )
            device.dump_error_at = 2
            device.dump_error = DeviceError(
                operation="dump_ui",
                reason="command_failed",
                operation_id="device-op-42",
            )
            with self.assertRaises(BossActionError) as raised:
                BossActions(device).acknowledge_dialog(
                    candidate.candidate_id, timeout_s=5.0
                )

        self.assertEqual(raised.exception.reason, "command_failed")
        self.assertTrue(raised.exception.effect_may_have_occurred)
        self.assertEqual(raised.exception.device_operation_id, "device-op-42")
        self.assertEqual([call[0] for call in device.calls].count("tap"), 1)

    def test_acknowledge_dialog_rejects_shared_identity_and_bounds_before_tap(self) -> None:
        """同资源同边界的重叠节点标记为歧义，确认时点击次数为零。"""

        xml = (
            '<hierarchy><node resource-id="com.hpbr.bosszhipin:id/dialog_root">'
            '<node text="温馨提示"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/dialog_confirm" text="知道了" '
            'clickable="true" bounds="[700,1300][900,1400]"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/dialog_confirm" text="继续" '
            'clickable="true" bounds="[700,1300][900,1400]"/>'
            '</node></hierarchy>'
        )
        with device_context(_FakeDevice, [snapshot(xml)], name='boss_test') as (trace, device):
            actions = BossActions(device)
            evidence = actions.capture_recovery_evidence(timeout_s=2.0)
            overlapping = [item for item in evidence.candidates if item.ambiguous]
            self.assertEqual(len(overlapping), 1)
            self.assertIsNone(overlapping[0].label)
            with self.assertRaises(BossActionError) as raised:
                actions.acknowledge_dialog(
                    overlapping[0].candidate_id, timeout_s=2.0
                )

        self.assertEqual(raised.exception.reason, "candidate_ambiguous")
        self.assertEqual([call[0] for call in device.calls].count("tap"), 0)

        mixed = (
            '<hierarchy><node resource-id="com.hpbr.bosszhipin:id/dialog_root">'
            '<node text="温馨提示"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/ack" text="知道了" '
            'clickable="true" bounds="[1,1][11,11]"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/ack" text="知道了" '
            'clickable="true" bounds="[1,1][11,11]"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/ack" text="知道了" '
            'clickable="true" bounds="[21,21][31,31]"/>'
            '</node></hierarchy>'
        )
        with device_context(_FakeDevice, [snapshot(mixed)], name='boss_test') as (trace, device):
            actions = BossActions(device)
            evidence = actions.capture_recovery_evidence(timeout_s=2.0)
            ambiguous = [item for item in evidence.candidates if item.ambiguous]
            separate = [item for item in evidence.candidates if not item.ambiguous]
            self.assertEqual(len(ambiguous), 1)
            self.assertEqual(len(separate), 1)
            self.assertEqual(separate[0].label, "知道了")
            with self.assertRaises(BossActionError) as raised:
                actions.acknowledge_dialog(
                    separate[0].candidate_id, timeout_s=2.0
                )

        self.assertEqual(raised.exception.reason, "candidate_ambiguous")
        self.assertEqual([call[0] for call in device.calls].count("tap"), 0)

    def test_acknowledge_dialog_uses_fraud_dialog_button_not_underlying_chat_button(self) -> None:
        """聊天 Activity 上的防骗弹窗被识别，且只点击弹窗内同名确认按钮。"""

        with device_context(_FakeDevice, [
                    snapshot(_chat_with_fraud_dialog_xml(), '.chat.single.activity.ChatRoomActivity'),
                    snapshot(_chat_xml(), '.chat.single.activity.ChatRoomActivity'),
                ], name='boss_test') as (trace, device):
            actions = BossActions(device)
            evidence = actions.capture_recovery_evidence(timeout_s=2.0)
            self.assertEqual(evidence.page.kind, PageKind.DIALOG)
            dialog_button = next(
                item for item in evidence.candidates
                if item.bounds == (700, 1300, 900, 1400)
            )
            chat_button = next(
                item for item in evidence.candidates
                if item.bounds == (10, 10, 210, 110)
            )
            self.assertEqual(dialog_button.label, "知道了")
            self.assertEqual(chat_button.label, "知道了")
            result = actions.acknowledge_dialog(
                dialog_button.candidate_id, timeout_s=5.0
            )
            taps = [call for call in device.calls if call[0] == "tap"]

        self.assertEqual(result.page.kind, PageKind.CHAT)
        self.assertEqual(len(taps), 1)
        self.assertEqual(taps[0][1:3], (800, 1350))

        with device_context(_FakeDevice, [
                    snapshot(_chat_with_fraud_dialog_xml(), '.chat.single.activity.ChatRoomActivity')
                ], name='boss_test') as (trace, device):
            actions = BossActions(device)
            evidence = actions.capture_recovery_evidence(timeout_s=2.0)
            chat_button = next(
                item for item in evidence.candidates
                if item.bounds == (10, 10, 210, 110)
            )
            with self.assertRaises(BossActionError) as raised:
                actions.acknowledge_dialog(
                    chat_button.candidate_id, timeout_s=2.0
                )

        self.assertEqual(raised.exception.reason, "candidate_stale")
        self.assertEqual([call[0] for call in device.calls].count("tap"), 0)

    def test_inline_chat_card_never_becomes_dialog_candidate_or_tap(self) -> None:
        """仅内嵌卡片的聊天页保持 CHAT，卡片按钮不是弹窗候选且无法被确认。"""

        with device_context(_FakeDevice, [snapshot(_inline_card_xml(), '.chat.single.activity.ChatRoomActivity')], name='boss_test') as (trace, device):
            actions = BossActions(device)
            evidence = actions.capture_recovery_evidence(timeout_s=2.0)
            card_button = next(
                item for item in evidence.candidates
                if item.bounds == (100, 900, 500, 1000)
            )
            with self.assertRaises(BossActionError) as raised:
                actions.acknowledge_dialog(card_button.candidate_id, timeout_s=2.0)

        self.assertEqual(evidence.page.kind, PageKind.CHAT)
        self.assertEqual(dialog_candidates(_inline_card_xml()), ())
        self.assertEqual(raised.exception.reason, "not_dialog_page")
        self.assertEqual([call[0] for call in device.calls].count("tap"), 0)

    def test_inline_chat_card_with_real_dialog_only_taps_outer_dismiss(self) -> None:
        """卡片与真实提醒并存时只点外层关闭，卡片与输入框保持零点击。"""

        with device_context(_FakeDevice, [
                    snapshot(_inline_card_xml(with_dialog=True), '.chat.single.activity.ChatRoomActivity'),
                    snapshot(_inline_card_xml(), '.chat.single.activity.ChatRoomActivity'),
                ], name='boss_test') as (trace, device):
            actions = BossActions(device)
            evidence = actions.capture_recovery_evidence(timeout_s=2.0)
            scoped = dialog_candidates(_inline_card_xml(with_dialog=True))
            card_button = next(
                item for item in evidence.candidates
                if item.bounds == (100, 900, 500, 1000)
            )
            with self.assertRaises(BossActionError) as raised:
                actions.acknowledge_dialog(card_button.candidate_id, timeout_s=2.0)
            self.assertEqual(raised.exception.reason, "candidate_stale")
            dismiss = next(item for item in scoped if item.label == "知道了")
            result = actions.acknowledge_dialog(
                dismiss.candidate_id, timeout_s=5.0, expected_label="知道了"
            )
            taps = [call for call in device.calls if call[0] == "tap"]

        self.assertEqual(evidence.page.kind, PageKind.DIALOG)
        self.assertNotIn((100, 900, 500, 1000), [item.bounds for item in scoped])
        self.assertNotIn((560, 900, 960, 1000), [item.bounds for item in scoped])
        self.assertEqual(result.page.kind, PageKind.CHAT)
        self.assertEqual(len(taps), 1)
        self.assertEqual(taps[0][1:3], (800, 1350))

    def test_acknowledge_dialog_requires_bound_dismiss_semantics(self) -> None:
        """未知确定文案即便唯一也不点击；关闭语义可执行，语义变化在点击前拒绝。"""

        with device_context(_FakeDevice, [
                    snapshot(_dialog_xml(acknowledge_label="关闭", extra_button=False), '.chat.single.activity.ChatRoomActivity'),
                    snapshot(_chat_xml(), '.chat.single.activity.ChatRoomActivity'),
                ], name='boss_test') as (trace, device):
            actions = BossActions(device)
            evidence = actions.capture_recovery_evidence(timeout_s=2.0)
            candidate = evidence.candidates[0]
            self.assertEqual(candidate.label, "关闭")
            result = actions.acknowledge_dialog(
                candidate.candidate_id, timeout_s=5.0, expected_label="关闭",
            )
            taps = [call for call in device.calls if call[0] == "tap"]

        self.assertEqual(result.page.kind, PageKind.CHAT)
        self.assertEqual(len(taps), 1)

        with device_context(_FakeDevice, [snapshot(_dialog_xml(acknowledge_label="确定", extra_button=False))], name='boss_test') as (trace, device):
            actions = BossActions(device)
            candidate = actions.capture_recovery_evidence(timeout_s=2.0).candidates[0]
            with self.assertRaises(BossActionError) as unsupported:
                actions.acknowledge_dialog(
                    candidate.candidate_id, timeout_s=2.0, expected_label="确定",
                )

        self.assertEqual(unsupported.exception.reason, "candidate_unsupported")
        self.assertEqual([call[0] for call in device.calls].count("tap"), 0)

        with device_context(_FakeDevice, [
                    snapshot(_dialog_xml(acknowledge_label="关闭", extra_button=False)),
                    snapshot(_dialog_xml(acknowledge_label="确认删除", extra_button=False)),
                ], name='boss_test') as (trace, device):
            actions = BossActions(device)
            candidate = actions.capture_recovery_evidence(timeout_s=2.0).candidates[0]
            device.index = 1
            with self.assertRaises(BossActionError) as changed:
                actions.acknowledge_dialog(
                    candidate.candidate_id, timeout_s=2.0, expected_label="关闭",
                )

        self.assertEqual(changed.exception.reason, "candidate_semantics_changed")
        self.assertEqual([call[0] for call in device.calls].count("tap"), 0)

    def test_acknowledge_dialog_rejects_non_contract_candidate_id_before_trace(self) -> None:
        """不符合 UiCandidateId 的外部文本在写 trace 前拒绝，不触发设备动作。"""

        with device_context(_FakeDevice, [snapshot(_dialog_xml())], name='boss_test') as (trace, device):
            actions = BossActions(device)
            for bad in (
                "",
                "cand id",
                "Cand_123",
                "cand-123",
                "cand_" + "a" * 40,
                "中文候选",
                123,
                None,
            ):
                with self.subTest(candidate_id=bad), self.assertRaises(ValueError):
                    actions.acknowledge_dialog(bad, timeout_s=2.0)
            log_text = Path(trace.log_path).read_text(encoding="utf-8")

        self.assertEqual(device.calls, [])
        self.assertEqual(log_text, "")


class BossAntiFraudModalTests(ClockTestCase):
    """验证精确求职防骗信息弹窗识别、防误关与仅截图安全关闭边界。"""

    PACKAGE = "com.hpbr.bosszhipin"
    ACTIVITY = ".chat.single.activity.ChatRoomActivity"

    def _anti_fraud_xml(
        self, *, title="求职防骗提醒", subtitle="谨防假offer",
        button="知道了", duplicate=False, extra="", container="dialog_root",
        with_chat=True,
    ) -> str:
        """构造精确防骗弹窗合成 XML，可选底层聊天控件与额外按钮。"""

        nodes = ""
        if title is not None:
            nodes += f'<node text="{title}"/>'
        if subtitle is not None:
            nodes += f'<node text="{subtitle}"/>'
        nodes += '<node text="警惕冒充HR、虚假录用Offer、刷单、下载APP等防骗提醒"/>'
        if button is not None:
            nodes += (
                f'<node text="{button}" clickable="true" '
                'bounds="[700,1300][900,1400]"/>'
            )
        if duplicate:
            nodes += (
                f'<node text="{button}" clickable="true" '
                'bounds="[700,1450][900,1550]"/>'
            )
        nodes += extra
        chat = (
            '<node resource-id="chat_root">'
            '<node resource-id="tv_content_text" text="合成消息"/>'
            '<node text="知道了" clickable="true" bounds="[10,10][210,110]"/>'
            '</node>'
            if with_chat else ""
        )
        return (
            f'<hierarchy>{chat}'
            f'<node resource-id="{container}">{nodes}</node></hierarchy>'
        )

    def test_exact_anti_fraud_modal_is_classified_dialog_and_scoped(self):
        """精确标题/副标题/唯一知道了识别为 DIALOG，且只暴露弹窗内按钮。"""

        xml = self._anti_fraud_xml()
        root = ET.fromstring(xml)
        dialog = navigation.anti_fraud_info_dialog(root)
        self.assertEqual(dialog.status, "ready")
        self.assertEqual(dialog.dismiss_bounds, (700, 1300, 900, 1400))
        self.assertEqual(dialog.dismiss_label, "知道了")
        page = navigation._classify_ui(
            self.PACKAGE, self.ACTIVITY, xml,
            boss_package=self.PACKAGE,
        )
        self.assertEqual(page.kind, PageKind.DIALOG)
        self.assertIn("anti_fraud_info_dialog", page.markers)
        scoped = dialog_candidates(xml)
        self.assertEqual(
            [item.bounds for item in scoped if item.label == "知道了"],
            [(700, 1300, 900, 1400)],
        )

        # 没有 dialog 资源时按共同容器作用域识别，仍不包含底层同名按钮。
        plain = self._anti_fraud_xml(container="overlay_panel")
        plain_page = navigation._classify_ui(
            self.PACKAGE, self.ACTIVITY, plain,
            boss_package=self.PACKAGE,
        )
        self.assertEqual(plain_page.kind, PageKind.DIALOG)
        self.assertIn("anti_fraud_info_dialog", plain_page.markers)
        self.assertEqual(
            [item.bounds for item in dialog_candidates(plain) if item.label == "知道了"],
            [(700, 1300, 900, 1400)],
        )

        # 仅含弹窗节点的无容器层级可识别；混入聊天内容时保守拒绝。
        bare = self._anti_fraud_xml(with_chat=False).replace(
            '<node resource-id="dialog_root">', '<node>',
        )
        self.assertEqual(
            navigation.anti_fraud_info_dialog(ET.fromstring(bare)).status,
            "ready",
        )
        mixed_root = (
            '<hierarchy>'
            '<node resource-id="tv_content_text" text="合成消息"/>'
            '<node text="求职防骗提醒"/><node text="谨防假offer"/>'
            '<node text="知道了" clickable="true" bounds="[700,1300][900,1400]"/>'
            '</hierarchy>'
        )
        self.assertEqual(
            navigation.anti_fraud_info_dialog(ET.fromstring(mixed_root)).reason,
            "scope_unbounded",
        )

    def test_similar_missing_duplicate_or_other_dialogs_are_not_ready(self):
        """相似文案、按钮缺失/重复、额外确认按钮与其它弹窗均不返回 ready。"""

        cases = (
            ("title_only", self._anti_fraud_xml(subtitle=None)),
            ("wrong_subtitle", self._anti_fraud_xml(subtitle="谨防假Offer优惠")),
            ("missing_button", self._anti_fraud_xml(button=None)),
            ("duplicate_button", self._anti_fraud_xml(duplicate=True)),
            ("extra_confirm", self._anti_fraud_xml(
                extra='<node text="确认" clickable="true" '
                      'bounds="[100,1500][300,1600]"/>',
            )),
            ("extra_payment", self._anti_fraud_xml(
                extra='<node text="立即支付" clickable="true" '
                      'bounds="[100,1500][300,1600]"/>',
            )),
        )
        for name, xml in cases:
            with self.subTest(case=name):
                dialog = navigation.anti_fraud_info_dialog(ET.fromstring(xml))
                self.assertEqual(dialog.status, "ambiguous")
                self.assertIsNone(dialog.dismiss_bounds)

        other_dialogs = (
            '<hierarchy><node resource-id="dialog_root">'
            '<node text="温馨提示"/><node text="知道了" clickable="true" '
            'bounds="[700,1300][900,1400]"/></node></hierarchy>',
            '<hierarchy><node resource-id="dialog_root">'
            '<node class="android.app.Dialog" resource-id="mTitleView" '
            'text="确定发送附件简历吗"/><node resource-id="ll_buttons"/>'
            '<node text="确定" clickable="true" bounds="[700,1300][900,1400]"/>'
            '<node text="取消" clickable="true" bounds="[400,1300][600,1400]"/>'
            '</node></hierarchy>',
            '<hierarchy><node text="登录"/><node resource-id="dialog_root">'
            '<node text="知道了" clickable="true" bounds="[700,1300][900,1400]"/>'
            '</node></hierarchy>',
            '<hierarchy><node resource-id="dialog_root">'
            '<node text="支付确认"/><node text="知道了" clickable="true" '
            'bounds="[700,1300][900,1400]"/></node></hierarchy>',
        )
        for xml in other_dialogs:
            with self.subTest(xml=xml[:40]):
                dialog = navigation.anti_fraud_info_dialog(ET.fromstring(xml))
                self.assertNotEqual(dialog.status, "ready")

    def test_empty_or_unparseable_chat_hierarchy_raises_recoverable_empty_ui(self):
        """ChatRoomActivity 空层级/损坏层级抛出 empty_ui，不伪装成空聊天页。"""

        for xml in ("<hierarchy/>", "<hierarchy>", "<hierarchy rotation=\"0\"/>"):
            with self.subTest(xml=xml), device_context(
                _FakeDevice, [snapshot(xml, self.ACTIVITY)],
                name="empty-chat-hierarchy",
            ) as (trace, device):
                actions = BossActions(device)
                for call in (
                    lambda: actions.inspect_page(timeout_s=2.0),
                    lambda: actions.read_page_snapshot(timeout_s=2.0),
                    lambda: actions.read_conversation(timeout_s=2.0),
                    lambda: actions.open_messages(timeout_s=2.0),
                ):
                    with self.assertRaises(BossActionError) as raised:
                        call()
                    self.assertEqual(raised.exception.reason, "empty_ui")
                    self.assertEqual(raised.exception.page.kind, PageKind.UNKNOWN)
                    self.assertIn("empty_hierarchy", raised.exception.page.markers)
                    self.assertIn("chat_activity", raised.exception.page.markers)

        # 非聊天 Activity 的空层级保持普通 unknown；损坏层级保持 invalid_page。
        with device_context(_FakeDevice, [
            snapshot("<hierarchy/>", ".OtherActivity"),
            snapshot("<hierarchy>", ".OtherActivity"),
        ], name="empty-other-activity") as (trace, device):
            actions = BossActions(device)
            page = actions.inspect_page(timeout_s=2.0)
            self.assertEqual(page.kind, PageKind.UNKNOWN)
            self.assertNotIn("empty_hierarchy", page.markers)
            device.index = 1
            with self.assertRaises(BossActionError) as raised:
                actions.inspect_page(timeout_s=2.0)
            self.assertEqual(raised.exception.reason, "invalid_page")

    def test_capture_recovery_evidence_falls_back_to_screenshot_only_in_chat(self):
        """聊天 Activity XML 采集失败或返回空层级时降级为仅截图证据。"""

        for case in ("dump_error", "empty_hierarchy"):
            with self.subTest(case=case), device_context(
                _FakeDevice, [snapshot(self._anti_fraud_xml(), self.ACTIVITY)],
                name=f"fraud-fallback-{case}",
            ) as (trace, device):
                if case == "dump_error":
                    device.dump_error_at = 1
                    device.dump_error = DeviceError(
                        operation="dump_ui", reason="invalid_output",
                        operation_id="device-op", effect_may_have_occurred=True,
                    )
                else:
                    device.snapshots = [snapshot("<hierarchy/>", self.ACTIVITY)]
                evidence = BossActions(device).capture_recovery_evidence(timeout_s=2.0)
                self.assertEqual(evidence.page.kind, PageKind.UNKNOWN)
                self.assertIn("visual_only", evidence.page.markers)
                self.assertEqual(evidence.ui_xml, "")
                self.assertTrue(evidence.screenshot)
                self.assertEqual(evidence.candidates, ())

        with device_context(
            _FakeDevice, [snapshot(self._anti_fraud_xml(), ".MainActivity")],
            name="fraud-fallback-other-activity",
        ) as (trace, device):
            device.dump_error_at = 1
            device.dump_error = DeviceError(
                operation="dump_ui", reason="invalid_output",
                operation_id="device-op", effect_may_have_occurred=True,
            )
            with self.assertRaises(BossActionError) as raised:
                BossActions(device).capture_recovery_evidence(timeout_s=2.0)
            self.assertEqual(raised.exception.reason, "invalid_output")

    def test_acknowledge_dialog_expected_surface_only_taps_exact_modal_button(self):
        """显式绑定防骗弹窗时点击弹窗内按钮一次；文案变化后零点击拒绝。"""

        xml = self._anti_fraud_xml()
        with device_context(_FakeDevice, [
            snapshot(xml, self.ACTIVITY),
            snapshot(_chat_xml(), self.ACTIVITY),
        ], name="fraud-ack") as (trace, device):
            actions = BossActions(device)
            evidence = actions.capture_recovery_evidence(timeout_s=2.0)
            candidate = next(
                item for item in evidence.candidates
                if item.bounds == (700, 1300, 900, 1400)
            )
            result = actions.acknowledge_dialog(
                candidate.candidate_id, timeout_s=5.0,
                expected_label="知道了", expected_surface="anti_fraud_info",
            )
            taps = [call for call in device.calls if call[0] == "tap"]
        self.assertEqual(result.page.kind, PageKind.CHAT)
        self.assertEqual(len(taps), 1)
        self.assertEqual(taps[0][1:3], (800, 1350))

        with device_context(_FakeDevice, [
            snapshot(xml, self.ACTIVITY),
            snapshot(_dialog_xml(), self.ACTIVITY),
        ], name="fraud-ack-changed") as (trace, device):
            actions = BossActions(device)
            candidate = next(
                item for item in actions.capture_recovery_evidence(timeout_s=2.0).candidates
                if item.bounds == (700, 1300, 900, 1400)
            )
            device.index = 1
            with self.assertRaises(BossActionError) as raised:
                actions.acknowledge_dialog(
                    candidate.candidate_id, timeout_s=2.0,
                    expected_label="知道了", expected_surface="anti_fraud_info",
                )
            self.assertEqual(raised.exception.reason, "candidate_stale")
            self.assertEqual([call[0] for call in device.calls].count("tap"), 0)

    def test_dismiss_anti_fraud_visual_presses_back_once_and_handles_unreadable_xml(self):
        """仅截图路径只发一次 BACK 安全关闭，不点击控件；XML 重读失败返回保守标记。"""

        with device_context(_FakeDevice, [
            snapshot(self._anti_fraud_xml(), self.ACTIVITY),
            snapshot(_chat_xml(), self.ACTIVITY),
        ], name="fraud-visual-back") as (trace, device):
            device.advance_on_back = True
            result = BossActions(device).dismiss_anti_fraud_visual(timeout_s=5.0)
            calls = [call[0] for call in device.calls]
        self.assertEqual(result.page.kind, PageKind.CHAT)
        self.assertEqual(calls.count("press_key"), 1)
        self.assertEqual(calls.count("tap"), 0)

        with device_context(_FakeDevice, [
            snapshot(self._anti_fraud_xml(), ".MainActivity"),
        ], name="fraud-visual-wrong-page") as (trace, device):
            with self.assertRaises(BossActionError) as raised:
                BossActions(device).dismiss_anti_fraud_visual(timeout_s=2.0)
            self.assertEqual(raised.exception.reason, "known_modal_page_mismatch")
            self.assertEqual([call[0] for call in device.calls].count("press_key"), 0)

        with device_context(_FakeDevice, [
            snapshot(self._anti_fraud_xml(), self.ACTIVITY),
        ], name="fraud-visual-still-no-xml") as (trace, device):
            device.dump_error_at = 1
            device.dump_error = DeviceError(
                operation="dump_ui", reason="invalid_output",
                operation_id="device-op", effect_may_have_occurred=True,
            )
            result = BossActions(device).dismiss_anti_fraud_visual(timeout_s=5.0)
            calls = [call[0] for call in device.calls]
        self.assertEqual(result.page.kind, PageKind.UNKNOWN)
        self.assertIn("visual_only", result.page.markers)
        self.assertEqual(calls.count("press_key"), 1)
        self.assertEqual(calls.count("tap"), 0)

        # post-BACK 读回空 hierarchy 的 empty_ui 也返回 visual_only 交上层视觉确认。
        with device_context(_FakeDevice, [
            snapshot("<hierarchy/>", self.ACTIVITY),
        ], name="fraud-visual-post-back-empty-ui") as (trace, device):
            result = BossActions(device).dismiss_anti_fraud_visual(timeout_s=5.0)
            calls = [call[0] for call in device.calls]
        self.assertEqual(result.page.kind, PageKind.UNKNOWN)
        self.assertIn("visual_only", result.page.markers)
        self.assertEqual(calls.count("press_key"), 1)
        self.assertEqual(calls.count("tap"), 0)


class ChatShortcutLocatorTests(ClockTestCase):
    """顶部工具栏只按精确标签和同边界可点击祖先定位。"""

    def _toolbar_xml(self, *, extra_card: bool = False, duplicate: bool = False) -> str:
        """构造含三个顶部入口的聊天 XML，可选叠加消息流同名标签。"""

        labels = "".join(
            f'<node clickable="true" bounds="[{index*200},20][{index*200+180},120]">'
            f'<node resource-id="com.hpbr.bosszhipin:id/mTextView" '
            f'text="{label}" bounds="[{index*200},20][{index*200+180},120]"/>'
            f"</node>"
            for index, label in enumerate(("发简历", "换微信", "换电话"))
        )
        duplicate_node = (
            '<node clickable="true" bounds="[0,20][180,120]">'
            '<node resource-id="com.hpbr.bosszhipin:id/mTextView" '
            'text="发简历" bounds="[0,20][180,120]"/></node>'
            if duplicate else ""
        )
        card = (
            '<node resource-id="com.hpbr.bosszhipin:id/mRecycleView">'
            '<node resource-id="com.hpbr.bosszhipin:id/ll_card_view">'
            '<node clickable="true" bounds="[0,900][180,1000]">'
            '<node resource-id="com.hpbr.bosszhipin:id/mTextView" '
            'text="换微信" bounds="[0,900][180,1000]"/></node>'
            '</node></node>'
            if extra_card else ""
        )
        return "<hierarchy>" + labels + duplicate_node + card + "</hierarchy>"

    def test_toolbar_bounds_finds_exact_label_with_same_bounds_ancestor(self) -> None:
        """三个顶部入口按精确标签定位；消息流同名卡片不参与工具栏。"""

        import xml.etree.ElementTree as ET

        from actions.boss import shortcuts

        root = ET.fromstring(self._toolbar_xml(extra_card=True))
        self.assertEqual(shortcuts._toolbar_bounds(root, "发简历"), ((0, 20, 180, 120), "ok"))
        self.assertEqual(shortcuts._toolbar_bounds(root, "换微信"), ((200, 20, 380, 120), "ok"))
        self.assertEqual(shortcuts._toolbar_bounds(root, "换电话"), ((400, 20, 580, 120), "ok"))
        toolbar = ET.fromstring(self._toolbar_xml().replace(
            "<hierarchy>", '<hierarchy><node resource-id="mTempExchangeLayout">',
        ).replace("</hierarchy>", "</node></hierarchy>"))
        button = toolbar[0][0]
        button[0].set("bounds", "[30,60][150,100]")
        self.assertEqual(shortcuts._toolbar_bounds(toolbar, "发简历"), ((0, 20, 180, 120), "ok"))
        button.append(toolbar[0][1][0])
        self.assertEqual(shortcuts._toolbar_bounds(toolbar, "发简历"), (None, "shortcut_not_clickable"))

    def test_toolbar_label_bounds_prefers_text_area_inside_container(self) -> None:
        """真实工具栏容器含图标和文字时，点击目标优先取文字自身 bounds。"""

        import xml.etree.ElementTree as ET

        from actions.boss import shortcuts

        root = ET.fromstring(
            '<hierarchy><node resource-id="mTempExchangeLayout">'
            '<node clickable="true" bounds="[540,249][810,427]">'
            '<node class="android.widget.ImageView" resource-id="mIconView" '
            'bounds="[642,277][708,343]"/>'
            '<node resource-id="mTextView" text="发简历" clickable="false" '
            'bounds="[626,354][725,399]"/>'
            '</node></node></hierarchy>'
        )
        self.assertEqual(shortcuts._toolbar_bounds(root, "发简历"), ((540, 249, 810, 427), "ok"))
        self.assertEqual(
            shortcuts._toolbar_icon_bounds(root, "发简历"), (642, 277, 708, 343)
        )
        self.assertEqual(
            shortcuts._toolbar_label_bounds(root, "发简历"), (626, 354, 725, 399)
        )

    def test_toolbar_bounds_rejects_duplicate_exact_label(self) -> None:
        """同屏出现两个顶部同名标签时返回歧义，不猜一个坐标。"""

        import xml.etree.ElementTree as ET

        from actions.boss import shortcuts

        root = ET.fromstring(self._toolbar_xml(duplicate=True))
        self.assertEqual(shortcuts._toolbar_bounds(root, "发简历"), (None, "shortcut_ambiguous"))

    def test_resume_sent_system_message_marks_done(self) -> None:
        """平台明确发送/查看附件的系统行可替代顶部「发简历」旧标签。"""

        from actions.boss import shortcuts

        for text in (
            "对方已同意，您的附件简历已发送给对方",
            "附件简历已发送",
            "对方已查看了您的附件简历",
            "您的附件简历 resume.zh 已发送给Boss",
            "您的附件简历 resume.zh 已发送给Boss点击查看附件",
        ):
            with self.subTest(text=text):
                self.assertTrue(shortcuts.resume_already_sent(
                    f'<hierarchy><node text="{text}"/></hierarchy>'))
        for text in ("附件简历请求已发送", "您的附件简历请求已发送"):
            with self.subTest(negative=text):
                self.assertFalse(shortcuts.resume_already_sent(
                    f'<hierarchy><node text="{text}"/></hierarchy>'))
        self.assertFalse(shortcuts.resume_already_sent("<hierarchy>"))

    def test_classify_top_entry_labels_follows_visual_toolbar_order(self) -> None:
        """真实工具栏从左到右是电话、微信、简历；请求中按位置判定到对应动作。"""

        from actions.boss import shortcuts

        label = (
            'resource-id="com.hpbr.bosszhipin:id/mTextView" '
            'enabled="true" visible-to-user="true"'
        )

        def xml(phone: str, wechat: str, resume: str) -> str:
            """按视觉顺序拼接三个顶部标签。"""

            return (
                "<hierarchy>"
                f'<node {label} text="{phone}" bounds="[86,354][185,399]"/>'
                f'<node {label} text="{wechat}" bounds="[356,354][455,399]"/>'
                f'<node {label} text="{resume}" bounds="[626,354][725,399]"/>'
                "</hierarchy>"
            )

        snapshot = _replay_snapshot(self, "unread_visual", "515b3de569226208", "capture")
        # 真实帧覆盖三入口可执行；请求中、已交换/已发送与重复标签仍由原 fake 覆盖。
        cases = (
            (
                snapshot[2],
                {"phone": "executable", "wechat": "executable", "resume": "executable"},
            ),
            (
                xml("换电话", "请求中", "发简历"),
                {"phone": "executable", "wechat": "requested", "resume": "executable"},
            ),
            (
                xml("已交换", "请求中", "已发简历"),
                {"phone": "done", "wechat": "requested", "resume": "done"},
            ),
            (
                xml("查看电话", "查看微信", "发简历"),
                {"phone": "done", "wechat": "done", "resume": "executable"},
            ),
            (
                xml("换电话", "换电话", "发简历"),
                {"phone": "unknown", "wechat": "unknown", "resume": "unknown"},
            ),
        )
        for content, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(shortcuts.classify_top_entry_labels(content), expected)


class ExchangeConfirmationTests(ClockTestCase):
    """交换微信/电话确认框无 dialog 资源时仍按结构识别为弹窗并唯一确认。"""

    def _xml(self, *, duplicate_confirm: bool = False, title: str = "确定与对方交换微信吗？") -> str:
        """构造含唯一交换标题、交换号和取消/确认按钮的合成弹窗。"""

        confirm = (
            '<node class="android.widget.TextView" text="确认" clickable="true" '
            'bounds="[562,1479][940,1600]"/>'
            '<node class="android.widget.TextView" text="确认" clickable="true" '
            'bounds="[562,1640][940,1760]"/>'
            if duplicate_confirm else
            '<node class="android.widget.TextView" text="确认" clickable="true" '
            'bounds="[562,1479][940,1600]"/>'
        )
        return (
            '<hierarchy package="com.hpbr.bosszhipin">'
            '<node class="android.widget.FrameLayout" bounds="[96,0][984,2356]">'
            '<node class="android.widget.LinearLayout" bounds="[96,712][984,1644]">'
            '<node resource-id="com.hpbr.bosszhipin:id/cl_container" bounds="[96,712][984,1413]">'
            f'<node resource-id="com.hpbr.bosszhipin:id/mTitleView" text="{title}" bounds="[151,1211][929,1279]"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/mExchangeText" text="synthetic-exchange-id" bounds="[420,969][694,1035]"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/mDescView" text="交换成功后，双方可以查看彼此的微信号" bounds="[151,1301][929,1413]"/>'
            '</node>'
            '<node class="android.widget.TextView" text="取消" clickable="true" bounds="[140,1479][518,1600]"/>'
            f'{confirm}'
            '</node></node></hierarchy>'
        )

    def test_exchange_confirmation_is_dialog_with_unique_confirm(self) -> None:
        """识别为 DIALOG，并提供唯一的确认候选，不依赖 dialog 资源命名。"""

        from actions.boss import navigation, recovery

        page = navigation._classify_ui(
            "com.hpbr.bosszhipin", ".chat.single.activity.ChatRoomActivity", self._xml(),
        )
        self.assertEqual(page.kind, PageKind.DIALOG)
        candidates = recovery.dialog_candidates(self._xml())
        self.assertEqual([item.label for item in candidates], ["取消", "确认"])
        self.assertFalse(any(item.ambiguous for item in candidates))

    def test_exchange_without_unique_buttons_stays_chat(self) -> None:
        """确认按钮重复或标题不符时保持 CHAT，不把普通聊天页升级为弹窗。"""

        from actions.boss import navigation

        for content in (
            self._xml(duplicate_confirm=True),
            self._xml(title="确定与对方交换手机号吗？"),
        ):
            with self.subTest(content=content[-80:]):
                page = navigation._classify_ui(
                    "com.hpbr.bosszhipin",
                    ".chat.single.activity.ChatRoomActivity",
                    content,
                )
                self.assertEqual(page.kind, PageKind.CHAT)


class ContinueJobConfirmationTests(ClockTestCase):
    """聊天内“已沟通过/新职位继续沟通”无 dialog 资源时仍按结构识别为弹窗。"""

    def _xml(self, *, duplicate_confirm: bool = False, inline_card: bool = False) -> str:
        """构造真实 cl_container 结构的继续沟通确认框。"""

        confirm = (
            '<node text="沟通新职位" class="android.widget.TextView" clickable="true" '
            'bounds="[562,1298][940,1419]"/>'
        )
        if duplicate_confirm:
            confirm += (
                '<node text="沟通新职位" class="android.widget.TextView" clickable="true" '
                'bounds="[562,1440][940,1560]"/>'
            )
        panel = (
            '<node class="android.widget.LinearLayout" bounds="[96,893][984,1463]">'
            '<node resource-id="com.hpbr.bosszhipin:id/cl_container" '
            'class="android.view.ViewGroup" bounds="[96,893][984,1232]">'
            '<node text="温馨提示" resource-id="com.hpbr.bosszhipin:id/tv_title" '
            'class="android.widget.TextView" bounds="[151,948][929,1016]"/>'
            '<node text="您与该Boss已沟通过，是否就新职位继续沟通？" '
            'resource-id="com.hpbr.bosszhipin:id/tv_content" class="android.widget.TextView" '
            'bounds="[151,1038][929,1150]"/>'
            '</node>'
            '<node resource-id="com.hpbr.bosszhipin:id/btn_container_view" '
            'class="android.widget.FrameLayout" bounds="[96,1298][984,1463]">'
            '<node resource-id="com.hpbr.bosszhipin:id/ll_buttons" '
            'class="android.widget.LinearLayout" bounds="[96,1298][984,1463]">'
            '<node text="取消" class="android.widget.TextView" clickable="true" '
            'bounds="[140,1298][518,1419]"/>'
            f'{confirm}'
            '</node></node></node>'
        )
        if inline_card:
            panel = (
                '<node resource-id="com.hpbr.bosszhipin:id/ll_card_view">'
                f'{panel}</node>'
            )
        return (
            '<hierarchy rotation="0" package="com.hpbr.bosszhipin">'
            '<node class="android.widget.FrameLayout" bounds="[0,0][1080,2400]">'
            f'{panel}'
            '</node></hierarchy>'
        )

    def test_continue_job_confirmation_is_dialog_with_unique_buttons(self) -> None:
        """真实结构识别为 DIALOG，取消与沟通新职位各自唯一。"""

        from actions.boss import navigation, recovery

        page = navigation._classify_ui(
            "com.hpbr.bosszhipin", ".chat.single.activity.ChatRoomActivity", self._xml(),
        )
        self.assertEqual(page.kind, PageKind.DIALOG)
        candidates = recovery.dialog_candidates(self._xml())
        self.assertEqual([item.label for item in candidates], ["取消", "沟通新职位"])
        self.assertFalse(any(item.ambiguous for item in candidates))

    def test_continue_job_prompt_inside_inline_card_or_duplicate_stays_chat(self) -> None:
        """内嵌卡片中的同名结构或按钮重复时保持 CHAT。"""

        from actions.boss import navigation

        for content in (
            self._xml(inline_card=True),
            self._xml(duplicate_confirm=True),
        ):
            with self.subTest(content=content[-80:]):
                page = navigation._classify_ui(
                    "com.hpbr.bosszhipin",
                    ".chat.single.activity.ChatRoomActivity",
                    content,
                )
                self.assertEqual(page.kind, PageKind.CHAT)


class InlineAttachmentConsentTests(ClockTestCase):
    """验证内嵌附件请求卡唯一识别、唯一同意点击、拒绝不误点与零点击边界。"""

    REF = ConversationRef(contact="示例联系人", company="示例公司")

    def test_parser_requires_unique_title_and_clickable_consent_in_message_flow(self) -> None:
        """仅唯一卡片标题与唯一可点击 tv_dialog_btn_right 同意返回 ready 边界。"""

        from actions.boss import shortcuts

        ready = shortcuts.inline_attachment_consent_target(
            _inline_attachment_chat_xml())
        self.assertEqual(ready.status, "ready")
        self.assertEqual(ready.consent_bounds, (560, 1000, 960, 1100))
        self.assertNotEqual(ready.consent_bounds, (100, 1000, 500, 1100))

        cases = (
            ("absent", _inline_attachment_chat_xml(include_title=False), "absent"),
            ("duplicate_card", _inline_attachment_chat_xml(cards=2), "ambiguous"),
            ("duplicate_consent", _inline_attachment_chat_xml(duplicate_consent=True), "ambiguous"),
            ("not_clickable", _inline_attachment_chat_xml(consent_clickable=False), "unavailable"),
            ("wrong_label", _inline_attachment_chat_xml(consent_label="拒绝"), "unavailable"),
        )
        for name, xml, expected in cases:
            with self.subTest(case=name):
                self.assertEqual(shortcuts.inline_attachment_consent_target(xml).status, expected)
        outside = (
            "<hierarchy>"
            '<node resource-id="com.hpbr.bosszhipin:id/tv_text" '
            'text="我想要一份您的附件简历，您是否同意" bounds="[10,10][500,80]"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/tv_dialog_btn_right" '
            'text="同意" clickable="true" bounds="[560,10][960,80]"/>'
            "</hierarchy>"
        )
        self.assertEqual(
            shortcuts.inline_attachment_consent_target(outside).status, "absent")

    def test_tap_inline_consent_clicks_only_consent_center_and_keeps_evidence(self) -> None:
        """点击唯一同意按钮一次（非拒绝），并回报聊天页 after 证据。"""

        before = _inline_attachment_chat_xml()
        after = _inline_attachment_chat_xml(sent=True)
        with device_context(_FakeDevice, [
            snapshot(before, ".chat.single.activity.ChatRoomActivity"),
            snapshot(after, ".chat.single.activity.ChatRoomActivity"),
        ], name="inline-consent") as (trace, device):
            device.screenshot_bytes = _shortcut_png()
            result = BossActions(device).tap_inline_attachment_consent(
                self.REF, timeout_s=5.0,
            )
            taps = [call for call in device.calls if call[0] == "tap"]

        self.assertEqual(result.clicks, 1)
        self.assertEqual(result.surface, "inline_attachment_request")
        self.assertEqual(result.status, "click_unconfirmed")
        self.assertEqual(len(taps), 1)
        self.assertEqual(taps[0][1:3], (760, 1050))
        self.assertIsNotNone(result.before)
        self.assertIsNotNone(result.after)
        self.assertIn("已发送给对方", result.after.ui_xml)
        self.assertIsNotNone(result.conversation_key)

    def test_tap_inline_consent_never_clicks_ambiguous_or_wrong_identity(self) -> None:
        """重复按钮/缺标题/身份不符均零点击，不误点拒绝或普通弹窗。"""

        cases = (
            ("duplicate", _inline_attachment_chat_xml(duplicate_consent=True),
             self.REF, "inline_ambiguous"),
            ("missing_clickable", _inline_attachment_chat_xml(consent_clickable=False),
             self.REF, "inline_unavailable"),
            ("absent", _inline_attachment_chat_xml(include_title=False),
             self.REF, "inline_absent"),
            ("wrong_identity", _inline_attachment_chat_xml(),
             ConversationRef(contact="其他联系人", company="示例公司"),
             "identity_mismatch"),
        )
        for name, xml, ref, expected in cases:
            with self.subTest(case=name):
                with device_context(_FakeDevice, [
                    snapshot(xml, ".chat.single.activity.ChatRoomActivity"),
                ], name=f"inline-consent-{name}") as (trace, device):
                    device.screenshot_bytes = _shortcut_png()
                    if expected == "identity_mismatch":
                        with self.assertRaises(BossActionError) as raised:
                            BossActions(device).tap_inline_attachment_consent(
                                ref, timeout_s=5.0,
                            )
                        self.assertEqual(raised.exception.reason, expected)
                        self.assertFalse(raised.exception.effect_may_have_occurred)
                    else:
                        result = BossActions(device).tap_inline_attachment_consent(
                            ref, timeout_s=5.0,
                        )
                        self.assertEqual(result.status, expected)
                        self.assertEqual(result.clicks, 0)
                    self.assertEqual(
                        [call[0] for call in device.calls].count("tap"), 0)

    def test_tap_inline_consent_reuses_verified_before_and_falls_back_when_stale(self) -> None:
        """before 通过身份/卡片/页面守卫时复用；身份不符时回退完整读取仍只点一次。"""

        before = _inline_attachment_chat_xml()
        after = _inline_attachment_chat_xml(sent=True)
        png = _shortcut_png()
        evidence = RecoveryEvidence(
            page=navigation._classify_ui(
                "com.hpbr.bosszhipin",
                ".chat.single.activity.ChatRoomActivity", before,
            ),
            ui_xml=before, screenshot=png, candidates=(),
        )
        with device_context(_FakeDevice, [
            snapshot(before, ".chat.single.activity.ChatRoomActivity"),
            snapshot(after, ".chat.single.activity.ChatRoomActivity"),
        ], name="inline-reuse") as (trace, device):
            device.screenshot_bytes = png
            result = BossActions(device).tap_inline_attachment_consent(
                self.REF, timeout_s=5.0, before=evidence,
            )
            calls = [call[0] for call in device.calls]
        self.assertEqual(result.clicks, 1)
        self.assertEqual(calls.count("tap"), 1)

        stale = replace(evidence, ui_xml=_inline_attachment_chat_xml(
            contact="其他联系人"))
        with device_context(_FakeDevice, [
            snapshot(before, ".chat.single.activity.ChatRoomActivity"),
            snapshot(after, ".chat.single.activity.ChatRoomActivity"),
        ], name="inline-stale") as (trace, device):
            device.screenshot_bytes = png
            result = BossActions(device).tap_inline_attachment_consent(
                self.REF, timeout_s=5.0, before=stale,
            )
            calls = [call[0] for call in device.calls]
        self.assertEqual(result.clicks, 1)
        self.assertEqual(calls.count("tap"), 1)


class BossChatShortcutTests(ClockTestCase):
    """覆盖当前聊天顶部入口单次点击、同名卡片排除和取消预览合同。"""

    def test_tap_uses_top_toolbar_label_not_same_label_message_card(self) -> None:
        """顶部同名入口与下方消息卡并存时只点击顶部同边界可点击祖先。"""

        before = _chat_shortcut_xml(top_label="换微信", card_label="换微信")
        after = _chat_shortcut_xml(
            top_label="换微信", card_label="换微信", with_dialog=True
        )
        with device_context(_FakeDevice, [
                    snapshot(before, '.chat.single.activity.ChatRoomActivity'),
                    snapshot(after, '.chat.single.activity.ChatRoomActivity'),
                ], name='boss_test') as (trace, device):
            result = BossActions(device).tap_chat_shortcut("wechat", timeout_s=5.0)
            taps = [call for call in device.calls if call[0] == "tap"]

        self.assertEqual(result.status, "preview_opened")
        self.assertEqual(result.clicks, 1)
        self.assertEqual(len(taps), 1)
        self.assertEqual(taps[0][1:3], (780, 130))
        self.assertEqual(result.page_after.kind, PageKind.DIALOG)
        self.assertIsNotNone(result.before)
        self.assertIsNotNone(result.after)
        self.assertIsNotNone(result.conversation_key)

    def _shortcut_evidence(self, xml: str, *, png: bytes | None = None) -> RecoveryEvidence:
        """按当前聊天 Activity 构造弹窗或聊天页面的合成配对证据。"""

        page = navigation._classify_ui(
            "com.hpbr.bosszhipin",
            ".chat.single.activity.ChatRoomActivity",
            xml,
        )
        return RecoveryEvidence(
            page=page, ui_xml=xml, screenshot=png or _shortcut_png(), candidates=(),
        )

    def test_tap_reuses_before_evidence_after_guards(self) -> None:
        """tap before 满足前台/页面/尺寸/标签守卫时复用证据，不重复读屏且只点一次。"""

        chat = _chat_shortcut_xml(top_label="换微信")
        after = _chat_shortcut_xml(top_label="换微信", with_dialog=True)
        png = _shortcut_png()
        evidence = self._shortcut_evidence(chat, png=png)
        with device_context(_FakeDevice, [
            snapshot(chat, ".chat.single.activity.ChatRoomActivity"),
            snapshot(after, ".chat.single.activity.ChatRoomActivity"),
        ], name="tap-before-reuse") as (trace, device):
            device.screenshot_bytes = png
            result = BossActions(device).tap_chat_shortcut(
                "wechat", timeout_s=5.0, before=evidence,
            )
            calls = [call[0] for call in device.calls]

        self.assertEqual(result.status, "preview_opened")
        self.assertEqual(result.clicks, 1)
        self.assertIs(result.before, evidence)
        self.assertEqual(calls.count("tap"), 1)
        self.assertEqual(calls.count("dump_ui"), 1)
        self.assertEqual(calls.count("screenshot"), 1)
        self.assertEqual(calls.count("foreground"), 2)

    def test_tap_before_guard_failure_falls_back_and_clicks_once(self) -> None:
        """前台/页面/身份/尺寸/标签不符时回退完整读取，仍只点击一次。"""

        chat = _chat_shortcut_xml(top_label="换微信")
        after = _chat_shortcut_xml(top_label="换微信", with_dialog=True)
        png = _shortcut_png()
        base = self._shortcut_evidence(chat, png=png)
        no_identity = (
            '<hierarchy>'
            '<node resource-id="com.hpbr.bosszhipin:id/mTextView" text="换微信" '
            'bounds="[700,100][860,160]"/>'
            '<node class="android.widget.EditText" '
            'resource-id="com.hpbr.bosszhipin:id/editText_with_scrollbar" '
            'bounds="[0,1500][900,1600]"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/tv_content_text" text="示例消息"/>'
            '</hierarchy>'
        )
        cases = (
            ("activity", replace(
                base, page=replace(base.page, activity=".OldChatActivity"))),
            ("page_kind", replace(
                base, page=PageState(
                    PageKind.DIALOG, "com.hpbr.bosszhipin",
                    ".chat.single.activity.ChatRoomActivity"))),
            ("bad_png", replace(base, screenshot=b"PNG")),
            ("corrupt_xml", replace(base, ui_xml="<hierarchy>")),
            ("missing_toolbar", self._shortcut_evidence(
                _chat_shortcut_xml(top_label="发简历"), png=png)),
            ("identity_missing", self._shortcut_evidence(no_identity, png=png)),
            ("size_mismatch", self._shortcut_evidence(
                chat, png=_shortcut_png(720, 1280))),
        )
        for name, evidence in cases:
            with self.subTest(case=name), device_context(_FakeDevice, [
                snapshot(chat, ".chat.single.activity.ChatRoomActivity"),
                snapshot(after, ".chat.single.activity.ChatRoomActivity"),
            ], name=f"tap-before-fallback-{name}") as (trace, device):
                device.screenshot_bytes = png
                result = BossActions(device).tap_chat_shortcut(
                    "wechat", timeout_s=5.0, before=evidence,
                )
                self.assertEqual(result.status, "preview_opened")
                self.assertEqual(result.clicks, 1)
                self.assertEqual(
                    len([call for call in device.calls if call[0] == "tap"]), 1)
                self.assertEqual(device.dump_count, 2)

    def test_confirm_reuses_dialog_before_evidence_and_clicks_once(self) -> None:
        """confirm before 通过前台/弹窗/语义守卫后跳过初读，确认一次并保留 after。"""

        dialog = _chat_shortcut_xml(top_label="换微信", with_dialog=True)
        after = _chat_shortcut_xml(top_label="换微信")
        png = _shortcut_png()
        evidence = self._shortcut_evidence(dialog, png=png)
        self.assertEqual(evidence.page.kind, PageKind.DIALOG)
        with device_context(_FakeDevice, [
            snapshot(dialog, ".chat.single.activity.ChatRoomActivity"),
            snapshot(after, ".chat.single.activity.ChatRoomActivity"),
        ], name="confirm-before-reuse") as (trace, device):
            device.screenshot_bytes = png
            result = BossActions(device).confirm_chat_shortcut(
                "wechat", timeout_s=5.0, before=evidence,
            )
            calls = [call[0] for call in device.calls]

        self.assertEqual(result.status, "closed")
        self.assertEqual(result.clicks, 1)
        self.assertIs(result.before, evidence)
        self.assertIsNotNone(result.after)
        self.assertEqual(calls.count("tap"), 1)
        self.assertEqual(calls.count("dump_ui"), 1)
        self.assertEqual(calls.count("screenshot"), 1)
        self.assertEqual(calls.count("foreground"), 2)

    def test_confirm_before_semantics_or_activity_mismatch_falls_back(self) -> None:
        """弹窗语义绑定不符或前台 Activity 改变时回退完整读取，不放行旧帧。"""

        dialog = _chat_shortcut_xml(top_label="换微信", with_dialog=True)
        after = _chat_shortcut_xml(top_label="换微信")
        png = _shortcut_png()
        evidence = self._shortcut_evidence(dialog, png=png)
        with device_context(_FakeDevice, [
            snapshot(dialog, ".chat.single.activity.ChatRoomActivity"),
            snapshot(after, ".chat.single.activity.ChatRoomActivity"),
        ], name="confirm-before-semantics") as (trace, device):
            device.screenshot_bytes = png
            result = BossActions(device).confirm_chat_shortcut(
                "resume", timeout_s=5.0, before=evidence,
            )
            self.assertEqual(result.status, "confirm_unavailable")
            self.assertEqual(result.clicks, 0)
            self.assertEqual(device.dump_count, 1)
            self.assertEqual(
                len([call for call in device.calls if call[0] == "tap"]), 0)
        stale = replace(
            evidence, page=replace(evidence.page, activity=".OldChatActivity"))
        with device_context(_FakeDevice, [
            snapshot(dialog, ".chat.single.activity.ChatRoomActivity"),
            snapshot(after, ".chat.single.activity.ChatRoomActivity"),
        ], name="confirm-before-activity") as (trace, device):
            device.screenshot_bytes = png
            result = BossActions(device).confirm_chat_shortcut(
                "wechat", timeout_s=5.0, before=stale,
            )
            self.assertEqual(result.status, "closed")
            self.assertEqual(result.clicks, 1)
            self.assertEqual(device.dump_count, 2)
            self.assertEqual(
                len([call for call in device.calls if call[0] == "tap"]), 1)

    def test_cross_border_resume_confirmation_is_dialog_and_confirms_once(self) -> None:
        """海外 HR 的「确定与对方交换简历吗？」确认框识别为 DIALOG 并唯一确认一次。"""

        import xml.etree.ElementTree as ET

        from actions.boss import navigation, recovery

        dialog = (
            '<hierarchy rotation="0" package="com.hpbr.bosszhipin">'
            '<node resource-id="android:id/content" class="android.widget.FrameLayout" '
            'bounds="[0,0][1080,2400]">'
            '<node resource-id="com.hpbr.bosszhipin:id/cl_container" bounds="[96,609][984,1515]">'
            '<node resource-id="com.hpbr.bosszhipin:id/mTitleView" text="确定与对方交换简历吗？" '
            'bounds="[151,1108][929,1176]"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/mDescView" '
            'text="与您沟通的BOSS正在中国大陆以外地区使用本平台。" bounds="[151,1217][929,1515]"/>'
            '</node>'
            '<node resource-id="com.hpbr.bosszhipin:id/ll_buttons" bounds="[96,1581][984,1746]">'
            '<node class="android.widget.TextView" text="取消" clickable="true" '
            'bounds="[140,1581][518,1702]"/>'
            '<node class="android.widget.TextView" text="确认" clickable="true" '
            'bounds="[562,1581][940,1702]"/>'
            '</node></node></hierarchy>'
        )
        after = (
            '<hierarchy>'
            '<node resource-id="com.hpbr.bosszhipin:id/chat_header_contact" text="张三"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/chat_header_company" text="示例公司"/>'
            '<node resource-id="com.hpbr.bosszhipin:id/tv_content_text" text="示例消息"/>'
            '</hierarchy>'
        )
        page = navigation._classify_ui(
            "com.hpbr.bosszhipin", ".chat.single.activity.ChatRoomActivity", dialog,
        )
        self.assertEqual(page.kind, PageKind.DIALOG)
        self.assertTrue(any(
            navigation.is_resume_confirmation(root)
            for root in navigation.dialog_roots(ET.fromstring(dialog))
        ))
        self.assertEqual(
            [item.label for item in recovery.dialog_candidates(dialog)],
            ["取消", "确认"],
        )
        with device_context(_FakeDevice, [
            snapshot(dialog, ".chat.single.activity.ChatRoomActivity"),
            snapshot(after, ".chat.single.activity.ChatRoomActivity"),
        ], name="cross-border-resume") as (trace, device):
            result = BossActions(device).confirm_chat_shortcut("resume", timeout_s=5.0)
            taps = [call for call in device.calls if call[0] == "tap"]
        self.assertEqual(result.clicks, 1)
        self.assertEqual(len(taps), 1)
        self.assertEqual(taps[0][1:3], (751, 1641))
        self.assertEqual(result.status, "closed")

    def test_tap_on_wrong_page_or_missing_label_clicks_nothing(self) -> None:
        """非聊天页、标签缺失或重复均保持零点击。"""
        cases = (
            (_messages_xml(), ".MainActivity", "not_chat_page"),
            (_chat_shortcut_xml(top_label="发简历"), ".chat.single.activity.ChatRoomActivity", "shortcut_unavailable"),
            (_chat_shortcut_xml(top_label="换微信", duplicate_top=True),
             ".chat.single.activity.ChatRoomActivity", "shortcut_ambiguous"),
        )
        results = []
        for xml, activity, status in cases:
            with self.subTest(status=status), device_context(_FakeDevice, [("com.hpbr.bosszhipin", activity, xml)], name="shortcut-unavailable") as (trace, device):
                result = BossActions(device).tap_chat_shortcut("wechat", timeout_s=2.0)
                results.append(result)
                self.assertEqual(result.status, status)
                self.assertEqual([call[0] for call in device.calls].count("tap"), 0)
        self.assertEqual(sum(result.clicks for result in results), 0)

    def test_top_entry_reports_observed_landing_without_replaying(self) -> None:
        """入口无可见变化时未确认；跳出聊天时报告页面变化，两条路径均只点一次。"""
        chat = _chat_shortcut_xml(top_label="发简历")
        cases = (
            ("unchanged", snapshot(chat, ".chat.single.activity.ChatRoomActivity"), "click_unconfirmed"),
            ("changed", snapshot(_jobs_xml(), ".resume.SendResumeActivity"), "page_changed"),
        )
        for case, after, status in cases:
            with self.subTest(case=case), device_context(_FakeDevice, [
                snapshot(chat, ".chat.single.activity.ChatRoomActivity"), after,
            ]) as (trace, device):
                result = BossActions(device).tap_chat_shortcut("resume", timeout_s=5.0)
                self.assertEqual(result.status, status)
                self.assertEqual(result.clicks, 1)
                self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)
                if case == "unchanged":
                    self.assertEqual(result.page_after.kind, PageKind.CHAT)


    def test_cancel_taps_only_explicit_cancel_and_verifies_original_chat(self) -> None:
        """关闭预览只点明确取消，不点确认，并在回到聊天后核对原会话。"""

        chat = _chat_shortcut_xml(top_label="换微信")
        dialog = _chat_shortcut_xml(top_label="换微信", with_dialog=True)
        with tempfile.TemporaryDirectory() as log_dir:
            trace, baseline = _trace_device(
                log_dir,
                [snapshot(chat, '.chat.single.activity.ChatRoomActivity')],
            )
            existing = BossActions(baseline).cancel_chat_shortcut(timeout_s=2.0)
            key = existing.conversation_key

            trace, device = _trace_device(
                log_dir,
                [
                    snapshot(dialog, '.chat.single.activity.ChatRoomActivity'),
                    snapshot(chat, '.chat.single.activity.ChatRoomActivity'),
                ],
            )
            result = BossActions(device).cancel_chat_shortcut(
                timeout_s=5.0, expected_conversation=key
            )
            taps = [call for call in device.calls if call[0] == "tap"]

        self.assertEqual(existing.status, "already_closed")
        self.assertEqual(result.status, "closed")
        self.assertEqual(result.identity, "verified")
        self.assertEqual(result.clicks, 1)
        self.assertEqual(len(taps), 1)
        self.assertEqual(taps[0][1:3], (250, 1350))

    def test_cancel_reports_mismatched_identity_and_never_claims_closed(self) -> None:
        """关闭后会话键不符时保留点击事实但不宣称已回到原会话。"""

        with device_context(_FakeDevice, [
                    snapshot(_chat_shortcut_xml(with_dialog=True), '.chat.single.activity.ChatRoomActivity'),
                    snapshot(_chat_shortcut_xml(contact="另一联系人"), '.chat.single.activity.ChatRoomActivity')                ], name='boss_test') as (trace, device):
            result = BossActions(device).cancel_chat_shortcut(
                timeout_s=5.0, expected_conversation="0000000000000000"
            )
            taps = [call for call in device.calls if call[0] == "tap"]

        self.assertEqual(result.status, "closed_unverified")
        self.assertEqual(result.reason, "identity_mismatch")
        self.assertEqual(result.identity, "mismatch")
        self.assertEqual(result.clicks, 1)
        self.assertEqual(len(taps), 1)

    def test_cancel_on_chat_or_without_explicit_cancel_clicks_nothing(self) -> None:
        """已在聊天、缺取消或重复取消控件均保持零点击。"""
        cases = (
            ({}, "already_closed"),
            (dict(with_dialog=True, dialog_cancel=False), "cancel_unavailable"),
            (dict(with_dialog=True, dialog_labels=("取消", "取消")), "cancel_ambiguous"),
        )
        results = []
        for kwargs, status in cases:
            with self.subTest(status=status), device_context(_FakeDevice, [
                    snapshot(_chat_shortcut_xml(**kwargs), '.chat.single.activity.ChatRoomActivity'),
                ], name="cancel-unavailable") as (trace, device):
                result = BossActions(device).cancel_chat_shortcut(timeout_s=2.0)
                results.append(result)
                self.assertEqual(result.status, status)
                self.assertEqual([call[0] for call in device.calls].count("tap"), 0)
        self.assertEqual(sum(result.clicks for result in results), 0)


if __name__ == "__main__":
    unittest.main()
