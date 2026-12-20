"""验证 B4 会话删除动作的唯一目标重定位、单次确认、结果核验与零重试合同。"""

from __future__ import annotations

import re
import hashlib
import json
import time
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from actions.boss import (
    BossActions,
    ConversationRef,
    ConversationSummary,
    DeleteConversationResult,
    ListPage,
    PageKind,
    PageState,
)
from actions.boss.navigation import _classify_ui
from actions.boss import cleanup
from actions.device.interface import DeviceError, DeviceKey
from actions.device.trace import TraceContext
from tests.support.fakes import SnapshotDevice
from tests.support.factories import ctx, page_state
from tests.support.xml import chat_page, dialog_page, list_page, node
from tests.replay.conversation_fixtures import catalog_frames, frame_xml
from database import OperationRecord, insert_operation, open_db
from workflows.context import RunContext


# 合成屏幕与控件矩形，仅用于离线定位断言，不来自任何真实截图或 XML。
_ROW_A = "[0,370][1080,555]"
_ROW_B = "[0,555][1080,740]"
_ROW_C = "[0,740][1080,925]"
# 浮层横向覆盖目标行中心 x=540，纵向紧贴行 A 下沿（555），距 5px。
_MENU_PIN = "[340,560][740,680]"
_MENU_DELETE = "[340,680][740,800]"
_MENU_DELETE_CENTER = (540, 740)
_CANCEL_BUTTON = "[180,1500][480,1600]"
_CONFIRM_CENTER = (750, 1550)

# 2026-12-09 实机几何：弹出层 root bounds 与内缩选项不同，回归 17px padding 造成的假阴性。
_REAL_TARGET_ROW = "[0,615][1080,825]"
_REAL_NEIGHBOR_ROW = "[0,825][1080,1035]"
_REAL_SURFACE = "[540,825][955,1101]"
_REAL_PIN = "[557,850][938,940]"
_REAL_DELETE = "[557,940][938,1030]"
_REAL_DELETE_CENTER = (747, 985)

# 各合成浮层变体首个 FrameLayout 外框；真机 hierarchy 根节点无 bounds，外框在其首个子节点。
_MENU_SURFACES = {
    "single": "[340,560][740,800]",
    "double": "[340,560][740,920]",
    "wrapped": "[340,560][740,800]",
    "misplaced": "[800,560][1000,800]",
    "far_vertical": "[340,1400][740,1640]",
    "none": "[340,560][740,680]",
}


def _bounds_tuple(value: str) -> tuple[int, int, int, int]:
    """把合成 bounds 字符串解析为整数矩形，供内缩文本节点计算。"""

    left, top, right, bottom = (int(part) for part in re.findall(r"\d+", value))
    return left, top, right, bottom


def _option_item(label: str, bounds: str) -> str:
    """构造可点击 cl_item 容器包裹内缩不可点击 tv_text 的真实菜单项。"""

    left, top, right, bottom = _bounds_tuple(bounds)
    text = f"[{left + 20},{top + 16}][{right - 20},{bottom - 16}]"
    return (
        '<node class="android.widget.LinearLayout" '
        'resource-id="com.hpbr.bosszhipin:id/cl_item" clickable="true" '
        f'bounds="{bounds}">'
        '<node class="android.widget.TextView" '
        'resource-id="com.hpbr.bosszhipin:id/tv_text" '
        f'text="{label}" bounds="{text}"/></node>'
    )


def _menu_options(*, delete: str = "single") -> str:
    """构造浮层选项节点，覆盖单个/多个/缺项/容器/错位等定位变体。"""

    if delete == "single":
        return (
            _option_item("置顶消息", _MENU_PIN)
            + _option_item("删除消息", _MENU_DELETE)
        )
    if delete == "double":
        return (
            _option_item("置顶消息", _MENU_PIN)
            + _option_item("删除消息", _MENU_DELETE)
            + _option_item("删除消息", "[340,800][740,920]")
        )
    if delete == "wrapped":
        # 文本不可点击、外层 cl_item 可点击：按最近可点击祖先解析到容器边界。
        return (
            _option_item("置顶消息", _MENU_PIN)
            + _option_item("删除消息", _MENU_DELETE)
        )
    if delete == "misplaced":
        # 浮层横向范围不含目标行中心 x=540：几何不匹配，不点击。
        return (
            _option_item("置顶消息", "[800,560][1000,680]")
            + _option_item("删除消息", "[800,680][1000,800]")
        )
    if delete == "far_vertical":
        # 浮层纵向远离目标行 A（下沿 555）：几何不匹配，不点击。
        return (
            _option_item("置顶消息", "[340,1400][740,1520]")
            + _option_item("删除消息", "[340,1520][740,1640]")
        )
    # none：只有“置顶消息”，缺少“删除消息”。
    return _option_item("置顶消息", _MENU_PIN)


def _popup_wrapper(surface: str, options: str) -> str:
    """把菜单项包进多层 FrameLayout/ll_list，外框落在首个 FrameLayout，模拟真实层级。"""

    return (
        f'<node class="android.widget.FrameLayout" bounds="{surface}">'
        f'<node class="android.widget.FrameLayout" bounds="{surface}">'
        '<node class="android.widget.LinearLayout" '
        'resource-id="com.hpbr.bosszhipin:id/ll_list" '
        f'bounds="{surface}">{options}</node></node></node>'
    )


def _menu_xml(*, delete: str = "single", surface: str | None = None) -> str:
    """构造长按后列表行仍在、浮层作为覆盖兄弟节点的消息页。

    根节点只有 rotation 没有 bounds；弹出层外框落在首个 FrameLayout 子节点，
    列表与筛选节点仅用于合成页面识别，不参与浮层几何绑定。
    """

    bounds = surface or _MENU_SURFACES[delete]
    return (
        '<hierarchy rotation="0">'
        '<node resource-id="tv_filter" text="筛选" clickable="true" bounds="[859,383][1025,457]"/>'
        '<node class="androidx.recyclerview.widget.RecyclerView" resource-id="recyclerView" '
        'scrollable="true" bounds="[0,370][1080,2218]">' + _three_rows() + '</node>'
        + _popup_wrapper(bounds, _menu_options(delete=delete)) + '</hierarchy>'
    )


def _menu_only_xml(*, delete: str = "single", surface: str | None = None) -> str:
    """模拟实机浮层独占 UI：列表行节点消失，仅剩筛选栏/列表容器与浮层选项。"""

    bounds = surface or _MENU_SURFACES[delete]
    return (
        '<hierarchy rotation="0">'
        '<node resource-id="tv_filter" text="筛选" clickable="true" bounds="[859,383][1025,457]"/>'
        '<node text="全部" bounds="[0,470][120,520]"/>'
        '<node text="未读" bounds="[130,470][250,520]"/>'
        '<node text="已读" bounds="[260,470][380,520]"/>'
        '<node class="androidx.recyclerview.widget.RecyclerView" resource-id="recyclerView" '
        'bounds="[0,370][1080,2218]"/>'
        + _popup_wrapper(bounds, _menu_options(delete=delete)) + '</hierarchy>'
    )


def _menu_fullscreen_ancestor_xml() -> str:
    """构造被全屏 FrameLayout 祖先包裹的浮层：最浅带 bounds 的共同祖先是全屏，应拒绝。"""

    inner = _popup_wrapper(_MENU_SURFACES["single"], _menu_options(delete="single"))
    return (
        '<hierarchy rotation="0">'
        '<node resource-id="tv_filter" text="筛选" clickable="true" bounds="[859,383][1025,457]"/>'
        '<node class="androidx.recyclerview.widget.RecyclerView" resource-id="recyclerView" '
        'scrollable="true" bounds="[0,370][1080,2218]">' + _three_rows() + '</node>'
        '<node class="android.widget.FrameLayout" bounds="[0,0][1080,2400]">'
        + inner + '</node></hierarchy>'
    )


def _real_list_xml(*, include_target: bool = True) -> str:
    """构造实机几何的消息列表：目标行 [0,615][1080,825]，长按点 x=540。"""

    rows = ""
    if include_target:
        rows += _row("c-1", "张三", bounds=_REAL_TARGET_ROW)
    rows += _row("c-2", "李四", bounds=_REAL_NEIGHBOR_ROW)
    return _list_xml(rows)


def _overlay_only_xml(*, delete: str = "single", surface: str | None = None) -> str:
    """构造实机形状的浮层独占 hierarchy：只剩弹出层节点，通用识别判 UNKNOWN。"""

    bounds = surface or _MENU_SURFACES[delete]
    return (
        '<hierarchy rotation="0">'
        + _popup_wrapper(bounds, _menu_options(delete=delete)) + '</hierarchy>'
    )


def _real_overlay_only_xml() -> str:
    """实机几何的浮层独占 hierarchy：外框 [540,825][955,1101]，无列表/筛选节点。"""

    options = (
        _option_item("置顶消息", _REAL_PIN)
        + _option_item("删除消息", _REAL_DELETE)
    )
    return '<hierarchy rotation="0">' + _popup_wrapper(_REAL_SURFACE, options) + '</hierarchy>'


def _row(
    conversation_id: str,
    contact: str,
    *,
    company: str = "示例公司",
    job: str = "后端工程师",
    bounds: str = _ROW_A,
    extra: str = "",
) -> str:
    """构造带公司、联系人、时间和预览的会话行；XML ID 不参与定位。"""

    return (
        f'<node class="android.view.ViewGroup" resource-id="conversation_row" '
        f'clickable="true" bounds="{bounds}" conversation-id="{conversation_id}">'
        f'<node resource-id="tv_name" text="{contact}" bounds="{bounds}"/>'
        f'<node resource-id="company" text="{company}"/>'
        f'<node resource-id="job" text="{job}"/>'
        '<node resource-id="tv_msg" text="合成预览" bounds="[228,462][888,514]"/>'
        '<node resource-id="tv_time_v2" text="10:20" bounds="[888,466][1025,511]"/>'
        f'{extra}</node>'
    )


def _incomplete_row(contact: str, *, bounds: str) -> str:
    """构造缺公司、职位与预览的邻行：身份字段不足，不能作为删除锚点。"""

    return (
        f'<node class="android.view.ViewGroup" resource-id="conversation_row" '
        f'clickable="true" bounds="{bounds}">'
        f'<node resource-id="tv_name" text="{contact}" bounds="{bounds}"/>'
        '<node resource-id="tv_msg" text="" bounds="[228,462][888,514]"/>'
        '<node resource-id="tv_time_v2" text="10:20" bounds="[888,466][1025,511]"/>'
        '</node>'
    )


def _list_xml(rows: str) -> str:
    """把会话行包裹进唯一 RecyclerView 的合成消息列表页。"""
    return list_page(rows, header=node(resource_id="tv_filter", text="筛选", clickable="true",
                                       bounds="[859,383][1025,457]"))


def _three_rows(*, include_a: bool = True) -> str:
    """构造 A/B/C 三行列表；include_a 控制目标行 A 是否仍存在。"""

    rows = ""
    if include_a:
        rows += _row("c-1", "张三", bounds=_ROW_A)
    rows += _row("c-2", "李四", bounds=_ROW_B)
    rows += _row("c-3", "王五", bounds=_ROW_C)
    return rows


def _dialog_xml(
    *, title: str = "温馨提示", body: str = "确认删除与 张三 的聊天吗？",
    cancel: bool = True, confirm: int = 1,
) -> str:
    """构造删除确认框，保留标题、正文、取消及多确认按钮变体。"""
    buttons = node(resource_id="btn_cancel", text="取消", clickable="true",
                   bounds=_CANCEL_BUTTON) if cancel else ""
    buttons += "".join(
        node(resource_id=f"btn_confirm_{index}", text="删除", clickable="true",
             bounds=f"[600,{1500 + index * 120}][900,{1600 + index * 120}]")
        for index in range(confirm)
    )
    return dialog_page(node(resource_id="tv_dialog_title", text=title)
                       + node(resource_id="tv_dialog_msg", text=body) + buttons,
                       class_name="android.app.Dialog", bounds="[0,0][1080,2400]")


# BOSS 专有删除确认框几何：cl_container 有限尺寸弹层，标题/正文/按钮栏共同归属它。
_PROP_CONTAINER = "[120,1000][960,1560]"
_PROP_FULLSCREEN = "[0,0][1080,2400]"
_PROP_TITLE = "[160,1040][920,1120]"
_PROP_CONTENT = "[160,1160][920,1360]"
_PROP_BAR = "[160,1440][920,1560]"
_PROP_CANCEL = "[180,1460][480,1540]"
_PROP_CONFIRM = "[600,1460][900,1540]"
_PROP_CONFIRM_CENTER = (750, 1500)
_PROP_PKG = "com.hpbr.bosszhipin:id/"


def _prop_button(label: str, base_bounds: str, index: int) -> str:
    """构造按钮栏内可点击按钮；重复项用不同横向边界以便解析为多个独立目标。"""

    left, top, right, bottom = _bounds_tuple(base_bounds)
    shift = index * 10
    bounds = f"[{left + shift},{top}][{right + shift},{bottom}]"
    resource = "btn_cancel" if label == "取消" else "btn_confirm"
    return (
        f'<node resource-id="{_PROP_PKG}{resource}" text="{label}" '
        f'clickable="true" bounds="{bounds}"/>'
    )


def _proprietary_confirm_xml(
    *,
    body: str = "确认删除与 张三 的聊天吗？",
    titles: int = 1,
    contents: int = 1,
    cancels: int = 1,
    confirms: int = 1,
    delete_in_bar: bool = True,
    full_screen: bool = False,
) -> str:
    """构造 BOSS 专有删除确认框：无 dialog 资源/class，经通用 classifier 应为 UNKNOWN。

    结构为 hierarchy 包装 → FrameLayout/LinearLayout/cl_container，其内含 tv_title、
    RecyclerView 包裹的 tv_content，以及 btn_container_view/ll_buttons 下的取消/删除按钮。
    """

    container_bounds = _PROP_FULLSCREEN if full_screen else _PROP_CONTAINER
    title_nodes = "".join(
        f'<node resource-id="{_PROP_PKG}tv_title" text="温馨提示" '
        f'bounds="{_PROP_TITLE}"/>' for _ in range(titles)
    )
    content_nodes = "".join(
        f'<node resource-id="{_PROP_PKG}tv_content" text="{body}" '
        f'bounds="{_PROP_CONTENT}"/>' for _ in range(contents)
    )
    cancel_nodes = "".join(
        _prop_button("取消", _PROP_CANCEL, index) for index in range(cancels)
    )
    confirm_nodes = "".join(
        _prop_button("删除", _PROP_CONFIRM, index) for index in range(confirms)
    )
    bar_contents = cancel_nodes + (confirm_nodes if delete_in_bar else "")
    outside_delete = "" if delete_in_bar else confirm_nodes
    return (
        '<hierarchy bounds="[0,0][1080,2400]">'
        '<node class="android.widget.FrameLayout">'
        '<node class="android.widget.LinearLayout">'
        f'<node resource-id="{_PROP_PKG}cl_container" bounds="{container_bounds}">'
        f'{title_nodes}'
        '<node class="androidx.recyclerview.widget.RecyclerView" '
        f'bounds="{_PROP_CONTENT}">{content_nodes}</node>'
        f'<node resource-id="{_PROP_PKG}btn_container_view" bounds="{_PROP_BAR}">'
        f'<node resource-id="{_PROP_PKG}ll_buttons" bounds="{_PROP_BAR}">'
        f'{bar_contents}</node></node>'
        f'{outside_delete}'
        '</node></node></node></hierarchy>'
    )


def _unknown_non_proprietary_xml() -> str:
    """构造无 cl_container/ll_buttons 的未知页，确认不可用时不得猜测点击。"""
    return (
        '<hierarchy bounds="[0,0][1080,2400]">'
        '<node resource-id="tv_hint" text="加载中" bounds="[400,1100][680,1160]"/>'
        '<node resource-id="btn_ok" text="删除" clickable="true" bounds="[600,1500][900,1600]"/>'
        '</hierarchy>'
    )


def _chat_xml() -> str:
    """构造已离开消息列表的合成聊天页，用于页面跳变断言。"""
    return chat_page(
        node(resource_id="tv_content_text", text="你好"),
        input_attributes=dict(resource_id="mServedView", class_="android.widget.EditText",
                              bounds="[0,2100][900,2200]"),
        send_attributes=dict(resource_id="send", text="发送", clickable="true",
                             bounds="[900,2100][1080,2200]"),
        bounds="[0,0][1080,2400]",
    )


class _FakeDevice(SnapshotDevice):
    """保留 B4 的 BACK 推进与禁止文本输入的替身合同。"""

    def __init__(self, trace: TraceContext, snapshots: list[str]) -> None:
        """使用删除用合成截图，BACK 关闭浮层并推进到下一帧。"""
        super().__init__(trace, snapshots, device_alias="b4-test")
        self.advance_on_back = True

    def _record(self, name, *args, timeout_s, parent_operation_id):
        """保留 B4 屏幕尺寸读取的原始事件名。"""
        super()._record("get_screen_size" if name == "screen_size" else name, *args,
                        timeout_s=timeout_s, parent_operation_id=parent_operation_id)

    def prepare_text_input(self, keyboard_package: str, *, timeout_s: float, parent_operation_id: str | None = None) -> object:
        """提供未使用的输入法准备接口。"""

        raise AssertionError("delete_conversation must not prepare text input")

    def restore_text_input(self, session: object, *, timeout_s: float, parent_operation_id: str | None = None) -> None:
        """提供未使用的输入法恢复接口。"""

        raise AssertionError("delete_conversation must not restore text input")

    def input_text(self, *args: object, **kwargs: object) -> None:
        """提供未使用的文本输入接口。"""

        raise AssertionError("delete_conversation must not input text")


def _tap_positions(device: _FakeDevice) -> list[tuple[int, int]]:
    """返回全部点击坐标，用于断言确认按钮仅点击一次。"""

    return [(call[1], call[2]) for call in device.calls if call[0] == "tap"]


def _back_count(device: _FakeDevice) -> int:
    """返回 BACK 按键次数，用于断言放弃浮层时恰好关闭一次。"""

    return sum(1 for call in device.calls if call[0] == "press_key" and call[1] == DeviceKey.BACK)


def _run(snapshots: list[str], ref: ConversationRef, *, dump_error_at: int | None = None,
         dump_error: DeviceError | None = None, screenshot_error: DeviceError | None = None,
         foregrounds: list[tuple[str, str]] | None = None,
         before: ListPage[ConversationSummary] | None = None):
    """在独立日志目录中构造假设备并执行一次删除动作。"""

    with ctx('b4-delete') as trace:
        device = _FakeDevice(trace, snapshots)
        device.dump_error_at = dump_error_at
        device.dump_error = dump_error
        device.screenshot_error = screenshot_error
        device.foregrounds = foregrounds
        result = BossActions(device).delete_conversation(
            ref, timeout_s=3.0, before=before,
        )
    return device, result


def _count(device: _FakeDevice, name: str) -> int:
    """统计指定设备原语调用次数，用于比较复用前后读取量。"""

    return sum(1 for call in device.calls if call[0] == name)


def _before_view(*, activity: str = ".MainActivity", xml: str | None = None):
    """构造调用方刚消费的列表视口，带页面、原始 XML 与截图证据。"""
    return ListPage(items=(), page=page_state(activity=activity),
                    ui_xml=xml if xml is not None else _list_xml(_three_rows()), screenshot=b"PNG")


def _cleanup_replay(
    test_case: unittest.TestCase,
) -> tuple[list[str], list[tuple[str, str]], ConversationRef]:
    """读取同次删除的四阶段真实 XML/前台，按确认正文核对第一行目标归属。"""

    indexed = {
        frame["frame_id"]: (run, frame) for run, frame in catalog_frames(test_case)
    }
    snapshots = []
    foregrounds = []
    for frame_id, phase in (
        ("d5c05195039c4760", "before"),
        ("f197290ea622dbad", "capture"),  # 长按浮层
        ("5f9f48b9bf3314ec", "capture"),  # 删除确认框
        ("9c08bf0c581ce78f", "after"),
    ):
        test_case.assertIn(frame_id, indexed, f"fixture={frame_id} reason=fixture_missing")
        run, frame = indexed[frame_id]
        test_case.assertEqual(run["producer"], "cleanup_delete")
        test_case.assertEqual(run["run_id"], "426e239c92876d9c")
        test_case.assertEqual(frame["boundary"]["phase"], phase)
        test_case.assertIsNotNone(frame["foreground"])
        foreground = frame["foreground"]
        foregrounds.append((foreground["package"], foreground["activity"]))
        xml = frame_xml(frame)
        ET.fromstring(xml)
        snapshots.append(xml)
    before = cleanup._snapshot(snapshots[0])
    test_case.assertGreater(len(before.items), 1)
    ref = before.items[0].ref
    body = next(
        node.get("text") for node in ET.fromstring(snapshots[2]).iter()
        if node.get("resource-id", "").endswith("/tv_content")
    )
    test_case.assertTrue(
        body == f"确认删除与 {ref.contact} 的聊天吗？",
        "fixture=5f9f48b9bf3314ec reason=confirmation_not_bound_to_first_row",
    )
    return snapshots, foregrounds, ref


class BossCleanupTests(unittest.TestCase):
    """覆盖删除动作的成功路径、零点击放弃和可能已生效的 unknown 结果。"""

    def test_unique_target_deletes_once_and_verifies_anchor(self) -> None:
        """真实四阶段回放绑定目标与确认正文，删除一次后目标消失且原邻居保留。"""

        snapshots, foregrounds, ref = _cleanup_replay(self)
        device, result = _run(snapshots, ref, foregrounds=foregrounds)
        self.assertIsInstance(result, DeleteConversationResult)
        self.assertEqual(result.status, "deleted")
        self.assertIsNone(result.reason)
        self.assertEqual(result.confirm_clicks, 1)
        self.assertFalse(result.effect_may_have_occurred)
        self.assertEqual(result.page_before.kind, PageKind.MESSAGES)
        self.assertEqual(result.page_after.kind, PageKind.MESSAGES)
        self.assertIsNotNone(result.before)
        self.assertIsNotNone(result.menu)
        self.assertIsNotNone(result.confirmation)
        self.assertIsNotNone(result.after)
        self.assertIsNotNone(result.target_key)
        self.assertEqual(_count(device, "long_press"), 1)
        self.assertEqual(len(_tap_positions(device)), 2)
        self.assertEqual(_back_count(device), 0)
        before = cleanup._snapshot(result.before.ui_xml)
        after = cleanup._snapshot(result.after.ui_xml)
        self.assertEqual(len(cleanup._matches(before, ref)), 1)
        self.assertEqual(cleanup._matches(after, ref), [])
        neighbor = before.items[1].ref
        self.assertEqual(len(cleanup._matches(after, neighbor)), 1)

    def test_long_press_dropped_retries_once_then_deletes(self) -> None:
        """首次长按被丢弃（页面仍是原列表）时同点重按一次并成功删除，删除点击仍仅一次。"""

        device, result = _run(
            [_list_xml(_three_rows()), _list_xml(_three_rows()),
             _menu_xml(delete="single"), _dialog_xml(),
             _list_xml(_three_rows(include_a=False))],
            ConversationRef(company="示例公司", contact="张三"),
        )
        self.assertEqual(result.status, "deleted")
        self.assertIsNone(result.reason)
        self.assertEqual(result.confirm_clicks, 1)
        # 首次长按未弹菜单，重按一次才弹出；确认删除仍只点击一次。
        self.assertEqual([call[0] for call in device.calls].count("long_press"), 2)
        self.assertEqual(_tap_positions(device).count(_CONFIRM_CENTER), 1)

    def test_missing_target_returns_zero_click_not_performed(self) -> None:
        """将已删目标在真实 after 列表重定位，身份不在当前视口时零长按零点击。"""

        snapshots, foregrounds, ref = _cleanup_replay(self)
        device, result = _run([snapshots[3]], ref, foregrounds=[foregrounds[3]])
        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.reason, "target_unavailable")
        self.assertEqual(result.confirm_clicks, 0)
        self.assertFalse(result.effect_may_have_occurred)
        self.assertEqual(_tap_positions(device), [])
        self.assertFalse(any(call[0] == "long_press" for call in device.calls))

    def test_duplicate_identity_is_ambiguous_without_click(self) -> None:
        """同公司同联系人的两行按歧义放弃，零点击零长按。"""

        rows = _row("c-1", "张三", bounds=_ROW_A) + _row("c-1", "张三", bounds=_ROW_B)
        device, result = _run(
            [_list_xml(rows)], ConversationRef(company="示例公司", contact="张三"),
        )
        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.reason, "target_ambiguous")
        self.assertEqual(result.confirm_clicks, 0)
        self.assertEqual(_tap_positions(device), [])
        self.assertFalse(any(call[0] == "long_press" for call in device.calls))

    def test_same_contact_at_different_companies_targets_requested_company(self) -> None:
        """同名联系人分属不同公司时，列表身份先绑定目标公司再核对联系人弹窗。"""

        rows = (
            _row("c-other", "Ann", company="其他公司", bounds=_ROW_A)
            + _row("c-target", "Ann", company="目标公司", bounds=_ROW_B)
        )
        after = _row("c-other", "Ann", company="其他公司", bounds=_ROW_A) + _row(
            "c-neighbor", "邻居", company="邻居公司", bounds=_ROW_C,
        )
        device, result = _run(
            [_list_xml(rows), _menu_xml(delete="single"),
             _dialog_xml(body="确认删除与 Ann 的聊天吗？"), _list_xml(after)],
            ConversationRef(company="目标公司", contact="Ann"),
        )
        self.assertEqual(result.status, "deleted")
        self.assertEqual(result.confirm_clicks, 1)
        self.assertEqual(_tap_positions(device).count(_CONFIRM_CENTER), 1)

    def test_incomplete_identity_returns_before_any_device_action(self) -> None:
        """缺少公司和预览哈希时在读取设备前放弃。"""

        device, result = _run(
            [_list_xml(_three_rows())], ConversationRef(contact="张三"),
        )
        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.reason, "identity_incomplete")
        self.assertEqual(device.calls, [])
        self.assertEqual(result.confirm_clicks, 0)

    def test_overlay_only_menu_reaches_confirmation_and_deletes(self) -> None:
        """浮层独占 UI、列表行消失时仍靠长按前行矩形绑定目标并成功删除。"""

        device, result = _run(
            [_list_xml(_three_rows()), _menu_only_xml(delete="single"),
             _dialog_xml(), _list_xml(_three_rows(include_a=False))],
            ConversationRef(company="示例公司", contact="张三"),
        )
        self.assertEqual(result.status, "deleted")
        self.assertIsNone(result.reason)
        self.assertEqual(result.confirm_clicks, 1)
        self.assertFalse(result.effect_may_have_occurred)
        self.assertEqual(result.page_before.kind, PageKind.MESSAGES)
        # 浮层内删除项点击一次、确认一次，无 BACK。
        self.assertEqual(_tap_positions(device)[0], _MENU_DELETE_CENTER)
        self.assertEqual(_tap_positions(device).count(_CONFIRM_CENTER), 1)
        self.assertEqual(_back_count(device), 0)

    def test_real_device_geometry_deletes_via_popup_surface(self) -> None:
        """真实菜单以外框绑定目标行，而非把内缩选项并集误作外框。"""

        snapshots, foregrounds, ref = _cleanup_replay(self)
        device, result = _run(snapshots, ref, foregrounds=foregrounds)
        self.assertEqual(result.status, "deleted")
        self.assertIsNone(result.reason)
        self.assertEqual(result.confirm_clicks, 1)
        self.assertFalse(result.effect_may_have_occurred)
        self.assertEqual(result.page_before.kind, PageKind.MESSAGES)
        self.assertIsNotNone(result.confirmation)
        # d5c05195039c4760 首行 [0,402][1080,612]：长按中心 (540,507)。
        # f197290ea622dbad 外框 x=540，cl_item 从 x=557 内缩，删除项中心 (747,810)。
        self.assertIn(("long_press", 540, 507, 850), [call[:4] for call in device.calls])
        self.assertIsNone(ET.fromstring(snapshots[1]).get("bounds"))
        self.assertEqual(_tap_positions(device)[0], (747, 810))
        self.assertEqual(len(_tap_positions(device)), 2)
        self.assertEqual(_back_count(device), 0)

    def test_overlay_only_unknown_same_activity_deletes(self) -> None:
        """真实浮层无列表节点且被识别为 UNKNOWN，同一前台仍完成绑定与删除。"""

        snapshots, foregrounds, ref = _cleanup_replay(self)
        self.assertEqual(len(set(foregrounds)), 1)
        self.assertEqual(cleanup._snapshot(snapshots[1]).items, ())
        device, result = _run(snapshots, ref, foregrounds=foregrounds)
        self.assertEqual(result.status, "deleted")
        self.assertIsNone(result.reason)
        self.assertEqual(result.confirm_clicks, 1)
        self.assertFalse(result.effect_may_have_occurred)
        self.assertEqual(result.page_before.kind, PageKind.MESSAGES)
        self.assertIsNotNone(result.menu)
        self.assertEqual(result.menu.page.kind, PageKind.UNKNOWN)
        self.assertEqual(_count(device, "long_press"), 1)
        self.assertEqual(len(_tap_positions(device)), 2)
        self.assertEqual(_back_count(device), 0)

    def test_overlay_only_unknown_foreground_mismatch_backs_out(self) -> None:
        """Activity 改变时 BACK 一次；外部包不可读时不 BACK、不点菜单。"""
        cases = (
            ("activity", "com.hpbr.bosszhipin", ".OtherActivity", "menu_identity_mismatch", 1),
            ("package", "com.example.other", ".MainActivity", "menu_close_unconfirmed", 0),
        )
        for case, package, activity, reason, backs in cases:
            with self.subTest(foreground=case):
                device, result = _run(
                    [_real_list_xml(), _real_overlay_only_xml(), _real_list_xml()],
                    ConversationRef(company="示例公司", contact="张三"),
                    foregrounds=[
                        ("com.hpbr.bosszhipin", ".MainActivity"), (package, activity),
                        ("com.hpbr.bosszhipin", ".MainActivity"),
                    ],
                )
                self.assertEqual(result.status, "not_performed")
                self.assertEqual(result.reason, reason)
                self.assertEqual(result.confirm_clicks, 0)
                self.assertEqual(_tap_positions(device), [])
                self.assertEqual(_back_count(device), backs)


    def test_overlay_only_unknown_geometry_variants_back_out(self) -> None:
        """UNKNOWN 页也要求唯一且几何绑定的菜单；不符时零点并一次 BACK。"""

        cases = {
            "misplaced": (_overlay_only_xml(delete="misplaced"), "menu_identity_mismatch"),
            "far_vertical": (_overlay_only_xml(delete="far_vertical"), "menu_identity_mismatch"),
            "missing_delete": (_overlay_only_xml(delete="none"), "menu_unavailable"),
            "ambiguous_delete": (_overlay_only_xml(delete="double"), "menu_ambiguous"),
        }
        for name, (menu_xml, reason) in cases.items():
            with self.subTest(geometry=name):
                device, result = _run(
                    [_real_list_xml(), menu_xml, _real_list_xml()],
                    ConversationRef(company="示例公司", contact="张三"),
                )
                self.assertEqual(result.status, "not_performed")
                self.assertEqual(result.reason, reason)
                self.assertEqual(result.confirm_clicks, 0)
                self.assertEqual(_tap_positions(device), [])
                self.assertEqual(_back_count(device), 1)

    def test_unavailable_or_ambiguous_menu_backs_out_and_keeps_target(self) -> None:
        """缺少或重复删除项都不点菜单，长按一次后 BACK 回到目标仍在的列表。"""
        for variant, reason in (("none", "menu_unavailable"), ("double", "menu_ambiguous")):
            with self.subTest(menu=variant):
                device, result = _run(
                    [_list_xml(_three_rows()), _menu_xml(delete=variant), _list_xml(_three_rows())],
                    ConversationRef(company="示例公司", contact="张三"),
                )
                self.assertEqual(result.status, "not_performed")
                self.assertEqual(result.reason, reason)
                self.assertEqual(result.confirm_clicks, 0)
                self.assertEqual(_tap_positions(device), [])
                self.assertEqual([call[0] for call in device.calls].count("long_press"), 1)
                self.assertEqual(_back_count(device), 1)


    def test_wrapped_delete_option_resolves_to_clickable_container(self) -> None:
        """真实菜单的不可点击 tv_text 绑定外层 cl_item，只点一次容器中心。"""

        snapshots, foregrounds, ref = _cleanup_replay(self)
        menu = ET.fromstring(snapshots[1])
        item = next(
            node for node in menu.iter()
            if node.get("resource-id", "").endswith("/cl_item")
            and any(child.get("text") == "删除消息" for child in node.iter())
        )
        label = next(node for node in item.iter() if node.get("text") == "删除消息")
        self.assertEqual(item.get("clickable"), "true")
        self.assertEqual(label.get("clickable"), "false")
        self.assertNotEqual(item.get("bounds"), label.get("bounds"))
        device, result = _run(snapshots, ref, foregrounds=foregrounds)
        self.assertEqual(result.status, "deleted")
        self.assertEqual(result.confirm_clicks, 1)
        # f197290ea622dbad 删除项 cl_item [557,750][938,871] 的中心。
        self.assertEqual(_tap_positions(device)[0], (747, 810))
        self.assertEqual(len(_tap_positions(device)), 2)

    def test_menu_geometry_mismatch_backs_out_without_click(self) -> None:
        """浮层外框与目标行几何不符或缺失时放弃并关闭浮层，绝不点击删除。

        覆盖横向偏离、纵向过远、外框本身全屏、全屏 FrameLayout 祖先、菜单项越出
        外框和所有共同祖先缺 bounds 六种变体。
        """

        cases = {
            "misplaced": _menu_xml(delete="misplaced"),
            "far_vertical": _menu_xml(delete="far_vertical"),
            "full_screen_surface": _menu_xml(delete="single", surface="[0,0][1080,2400]"),
            "full_screen_ancestor": _menu_fullscreen_ancestor_xml(),
            "option_outside_surface": _menu_xml(
                delete="single", surface="[340,560][740,680]"
            ),
            "surface_without_bounds": (
                '<hierarchy rotation="0">'
                '<node resource-id="tv_filter" text="筛选" clickable="true" '
                'bounds="[859,383][1025,457]"/>'
                '<node class="androidx.recyclerview.widget.RecyclerView" '
                'resource-id="recyclerView" bounds="[0,370][1080,2218]">' + _three_rows()
                + '</node>'
                '<node class="android.widget.FrameLayout">' + _menu_options(delete="single")
                + '</node></hierarchy>'
            ),
        }
        for name, menu_xml in cases.items():
            with self.subTest(geometry=name):
                device, result = _run(
                    [_list_xml(_three_rows()), menu_xml,
                     _list_xml(_three_rows())],
                    ConversationRef(company="示例公司", contact="张三"),
                )
                self.assertEqual(result.status, "not_performed")
                self.assertEqual(result.reason, "menu_identity_mismatch")
                self.assertEqual(_tap_positions(device), [])
                self.assertEqual(_back_count(device), 1)

    def test_menu_read_failure_backs_out_without_effect(self) -> None:
        """长按后读取浮层失败但未点删除时，按一次 BACK 关闭并返回零点 not_performed。"""

        device, result = _run(
            [_list_xml(_three_rows()), _menu_xml(delete="single"),
             _list_xml(_three_rows())],
            ConversationRef(company="示例公司", contact="张三"),
            dump_error_at=2,
            dump_error=DeviceError(operation="dump_ui", reason="disconnected", operation_id="dev-1"),
        )
        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.reason, "disconnected")
        self.assertEqual(result.confirm_clicks, 0)
        self.assertFalse(result.effect_may_have_occurred)
        self.assertEqual(_tap_positions(device), [])
        self.assertEqual(_back_count(device), 1)

    def test_abandon_reports_unconfirmed_when_target_gone_after_back(self) -> None:
        """关闭浮层后目标行已不在列表时，返回未确认的 not_performed 且零点击。"""

        device, result = _run(
            [_list_xml(_three_rows()), _menu_xml(delete="none"),
             _list_xml(_three_rows(include_a=False))],
            ConversationRef(company="示例公司", contact="张三"),
        )
        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.reason, "menu_close_unconfirmed")
        self.assertEqual(_tap_positions(device), [])
        self.assertEqual(_back_count(device), 1)

    def test_invalid_confirmation_dialog_never_clicks_delete(self) -> None:
        """标题、正文、联系人、取消按钮或确认唯一性不符时均零确认点击。"""
        cases = (
            ("title", dict(title="提示"), "title_missing"),
            ("body", dict(body="确定要删除吗"), "body_missing"),
            ("contact", dict(body="确认删除与 李四 的聊天吗？"), "contact_mismatch"),
            ("cancel", dict(cancel=False), "buttons_mismatch"),
            ("duplicate_confirm", dict(confirm=2), "buttons_mismatch"),
        )
        for case, kwargs, reason in cases:
            with self.subTest(dialog=case):
                device, result = _run(
                    [_list_xml(_three_rows()), _menu_xml(delete="single"), _dialog_xml(**kwargs)],
                    ConversationRef(company="示例公司", contact="张三"),
                )
                self.assertEqual(result.status, "not_performed")
                self.assertEqual(result.reason, reason)
                self.assertEqual(result.confirm_clicks, 0)
                self.assertEqual(_tap_positions(device).count(_CONFIRM_CENTER), 0)


    def test_proprietary_confirmation_unknown_same_foreground_deletes(self) -> None:
        """真实专有确认框通用分类为 UNKNOWN，正文与目标一致时确认一次。"""

        snapshots, foregrounds, ref = _cleanup_replay(self)
        package, activity = foregrounds[2]
        classified = _classify_ui(package, activity, snapshots[2])
        self.assertEqual(classified.kind, PageKind.UNKNOWN)
        device, result = _run(snapshots, ref, foregrounds=foregrounds)
        self.assertEqual(result.status, "deleted")
        self.assertIsNone(result.reason)
        self.assertEqual(result.confirm_clicks, 1)
        self.assertFalse(result.effect_may_have_occurred)
        self.assertEqual(result.confirmation.page.kind, PageKind.UNKNOWN)
        self.assertEqual(len(_tap_positions(device)), 2)
        self.assertEqual(_count(device, "long_press"), 1)
        self.assertEqual(_back_count(device), 0)

    def test_proprietary_confirmation_buttons_below_container_deletes(self) -> None:
        """真实确认按钮栏位于正文容器外且在其下方，仍绑定该确认框并删除一次。"""

        snapshots, foregrounds, ref = _cleanup_replay(self)
        root = ET.fromstring(snapshots[2])
        container = next(
            node for node in root.iter()
            if node.get("resource-id", "").endswith("/cl_container")
        )
        buttons = next(
            node for node in root.iter()
            if node.get("resource-id", "").endswith("/ll_buttons")
        )
        self.assertNotIn(buttons, tuple(container.iter()))
        self.assertGreater(
            _bounds_tuple(buttons.get("bounds"))[1],
            _bounds_tuple(container.get("bounds"))[3],
        )
        device, result = _run(snapshots, ref, foregrounds=foregrounds)
        self.assertEqual(result.status, "deleted")
        self.assertIsNone(result.reason)
        self.assertEqual(result.confirm_clicks, 1)
        self.assertEqual(result.confirmation.page.kind, PageKind.UNKNOWN)
        self.assertEqual(len(_tap_positions(device)), 2)
        self.assertEqual(_back_count(device), 0)

    def test_proprietary_confirmation_contact_mismatch_zero_click(self) -> None:
        """专有确认框点名其他联系人（非子串包含反向）时零点放弃。"""

        cases = {
            "other_contact": "确认删除与 李四 的聊天吗？",
            "substring": "确认删除与 张三丰 的聊天吗？",
            "extra_content": "确认删除与 张三 的聊天吗？确认删除与 李四 的聊天吗？",
        }
        for name, body in cases.items():
            with self.subTest(body=name):
                device, result = _run(
                    [_real_list_xml(), _real_overlay_only_xml(),
                     _proprietary_confirm_xml(body=body)],
                    ConversationRef(company="示例公司", contact="张三"),
                )
                self.assertEqual(result.status, "not_performed")
                self.assertIn(result.reason, {"contact_mismatch", "body_missing"})
                self.assertEqual(result.confirm_clicks, 0)
                self.assertEqual(_tap_positions(device).count(_PROP_CONFIRM_CENTER), 0)

    def test_proprietary_confirmation_structure_variants_zero_click(self) -> None:
        """专有结构不唯一/按钮越出按钮栏/全屏 surface 时零点放弃，不猜测。"""

        cases = {
            "duplicate_title": (_proprietary_confirm_xml(titles=2), "title_missing"),
            "duplicate_content": (_proprietary_confirm_xml(contents=2), "body_missing"),
            "duplicate_cancel": (_proprietary_confirm_xml(cancels=2), "buttons_mismatch"),
            "duplicate_delete": (_proprietary_confirm_xml(confirms=2), "buttons_mismatch"),
            "delete_outside_bar": (
                _proprietary_confirm_xml(delete_in_bar=False), "buttons_mismatch"
            ),
            "full_screen_surface": (
                _proprietary_confirm_xml(full_screen=True),
                "confirmation_identity_mismatch",
            ),
        }
        for name, (confirm_xml, reason) in cases.items():
            with self.subTest(structure=name):
                device, result = _run(
                    [_real_list_xml(), _real_overlay_only_xml(), confirm_xml],
                    ConversationRef(company="示例公司", contact="张三"),
                )
                self.assertEqual(result.status, "not_performed")
                self.assertEqual(result.reason, reason)
                self.assertEqual(result.confirm_clicks, 0)
                self.assertEqual(_tap_positions(device).count(_PROP_CONFIRM_CENTER), 0)

    def test_proprietary_confirmation_foreground_mismatch_zero_click(self) -> None:
        """专有确认框所在前台与动作前不一致（Activity 或包）时零点放弃。"""

        cases = {
            # Activity 改变：仍返回 XML，但 _same_foreground 不成立 → confirmation_unavailable。
            "activity_mismatch": (
                [
                    ("com.hpbr.bosszhipin", ".MainActivity"),
                    ("com.hpbr.bosszhipin", ".MainActivity"),
                    ("com.hpbr.bosszhipin", ".OtherActivity"),
                ],
                "confirmation_unavailable",
            ),
            # 包改变：_read_page 对非 BOSS 前台不返回 XML → page_unreadable。
            "package_mismatch": (
                [
                    ("com.hpbr.bosszhipin", ".MainActivity"),
                    ("com.hpbr.bosszhipin", ".MainActivity"),
                    ("com.example.other", ".MainActivity"),
                ],
                "page_unreadable",
            ),
        }
        for name, (sequence, reason) in cases.items():
            with self.subTest(foreground=name):
                snapshots = [_real_list_xml(), _real_overlay_only_xml(),
                             _proprietary_confirm_xml(), _real_list_xml()]
                device, result = _run(
                    snapshots,
                    ConversationRef(company="示例公司", contact="张三"),
                    foregrounds=sequence,
                )
                self.assertEqual(result.status, "not_performed" if reason == "confirmation_unavailable" else "unknown")
                self.assertEqual(result.reason, reason)
                self.assertEqual(result.confirm_clicks, 0)
                self.assertEqual(_tap_positions(device).count(_PROP_CONFIRM_CENTER), 0)

    def test_unknown_non_proprietary_confirmation_zero_click(self) -> None:
        """非专有结构的 UNKNOWN 页不得被误判为确认框，零点放弃。"""

        device, result = _run(
            [_real_list_xml(), _real_overlay_only_xml(), _unknown_non_proprietary_xml()],
            ConversationRef(company="示例公司", contact="张三"),
        )
        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.reason, "confirmation_unavailable")
        self.assertEqual(result.confirm_clicks, 0)
        self.assertEqual(_tap_positions(device).count(_PROP_CONFIRM_CENTER), 0)

    def test_contact_confirmation_uses_normalized_exact_identity(self) -> None:
        """联系人仅空白/标点归一后精确相等；前后缀与额外正文均拒绝坐标。"""

        from actions.boss.cleanup import (
            _dialog_verdict,
            _normalized,
            _proprietary_confirmation_verdict,
        )
        import xml.etree.ElementTree as ET

        self.assertEqual(_normalized(" A-n n？ "), "a-nn？")
        accepted = _proprietary_confirmation_verdict(
            ET.fromstring(_proprietary_confirm_xml(body="确认删除与 A-n n 的聊天吗？")),
            "Ann",
        )
        self.assertEqual(accepted[0], "ok")
        self.assertIsNotNone(accepted[1])
        standard_accepted = _dialog_verdict(
            ET.fromstring(_dialog_xml(body="确认删除与 A-n n 的聊天吗？")), "Ann",
        )
        self.assertEqual(standard_accepted[0], "ok")
        self.assertIsNotNone(standard_accepted[1])
        for body in (
            "确认删除与 Anna 的聊天吗？",
            "确认删除与 Ann 的聊天吗？额外说明",
            "确认删除与 Ann 的聊天吗？确认删除与 Bob 的聊天吗？",
        ):
            with self.subTest(body=body):
                verdict = _proprietary_confirmation_verdict(
                    ET.fromstring(_proprietary_confirm_xml(body=body)), "Ann",
                )
                self.assertNotEqual(verdict[0], "ok")
                self.assertIsNone(verdict[1])

        for body in (
            "确认删除与 Anna 的聊天吗？",
            "确认删除与 Ann 的聊天吗？附加文字",
        ):
            with self.subTest(standard_body=body):
                verdict = _dialog_verdict(
                    ET.fromstring(_dialog_xml(body=body)), "Ann",
                )
                self.assertNotEqual(verdict[0], "ok")
                self.assertIsNone(verdict[1])

    def test_standard_dialog_still_present_alongside_proprietary_path(self) -> None:
        """标准物理弹窗（dialog 资源）仍走原 DIALOG 分支，不被专有兼容结构影响。"""

        device, result = _run(
            [_list_xml(_three_rows()), _menu_xml(delete="single"),
             _dialog_xml(), _list_xml(_three_rows(include_a=False))],
            ConversationRef(company="示例公司", contact="张三"),
        )
        self.assertEqual(result.status, "deleted")
        self.assertEqual(result.confirm_clicks, 1)
        self.assertEqual(result.confirmation.page.kind, PageKind.DIALOG)
        self.assertEqual(_tap_positions(device).count(_CONFIRM_CENTER), 1)

    def test_unconfirmed_delete_effect_is_unknown_without_replay(self) -> None:
        """目标仍在、离开列表、读失败或邻居锚点缺失均保留 unknown，确认只点一次。"""
        cases = (
            ("target", _list_xml(_three_rows(include_a=True)), "target_still_present", {}),
            ("page", _chat_xml(), "left_messages", {}),
            ("read", _list_xml(_three_rows(include_a=False)), "disconnected", dict(
                dump_error_at=4,
                dump_error=DeviceError(operation="dump_ui", reason="disconnected", operation_id="dev-1"),
            )),
            ("anchor", _list_xml(_row("c-3", "王五", bounds=_ROW_C)), "anchor_missing", {}),
        )
        for case, after, reason, kwargs in cases:
            with self.subTest(effect=case):
                device, result = _run(
                    [_list_xml(_three_rows()), _menu_xml(delete="single"), _dialog_xml(), after],
                    ConversationRef(company="示例公司", contact="张三"), **kwargs,
                )
                self.assertEqual(result.status, "unknown")
                self.assertEqual(result.reason, reason)
                self.assertEqual(result.confirm_clicks, 1)
                self.assertTrue(result.effect_may_have_occurred)
                self.assertEqual(_tap_positions(device).count(_CONFIRM_CENTER), 1)


    def test_viewport_edge_target_uses_farther_complete_anchor(self) -> None:
        """目标在视口首/末行、紧邻行身份不完整时，用更远一行的完整身份作锚点。

        修复前只检查紧邻行，紧邻行 `conversation_identity` 为 None 时锚点为空，
        删除后 `any(...)` 恒为 False，会把已成功的删除误判为 `anchor_missing`。
        """

        cases = {
            "first_row": (
                _row("c-1", "张三", bounds=_ROW_A)
                + _incomplete_row("李四", bounds=_ROW_B)
                + _row("c-3", "王五", bounds=_ROW_C),
                ConversationRef(company="示例公司", contact="张三"),
                _dialog_xml(),
                _incomplete_row("李四", bounds=_ROW_A)
                + _row("c-3", "王五", bounds=_ROW_B),
            ),
            "last_row": (
                _row("c-1", "张三", bounds=_ROW_A)
                + _incomplete_row("李四", bounds=_ROW_B)
                + _row("c-3", "王五", bounds=_ROW_C),
                ConversationRef(company="示例公司", contact="王五"),
                _dialog_xml(body="确认删除与 王五 的聊天吗？"),
                _row("c-1", "张三", bounds=_ROW_A)
                + _incomplete_row("李四", bounds=_ROW_B),
            ),
        }
        for name, (before_rows, ref, dialog_xml, after_rows) in cases.items():
            with self.subTest(edge=name):
                device, result = _run(
                    [_list_xml(before_rows), _menu_xml(delete="single"),
                     dialog_xml, _list_xml(after_rows)],
                    ref,
                )
                self.assertEqual(result.status, "deleted")
                self.assertIsNone(result.reason)
                self.assertEqual(result.confirm_clicks, 1)
                self.assertFalse(result.effect_may_have_occurred)
                self.assertEqual(_tap_positions(device).count(_CONFIRM_CENTER), 1)

    def test_all_other_rows_incomplete_identity_stays_anchor_missing(self) -> None:
        """视口内其它行身份都不完整时没有可用锚点，仍按 unknown 而非删除成功。"""

        rows = (
            _row("c-1", "张三", bounds=_ROW_A)
            + _incomplete_row("李四", bounds=_ROW_B)
            + _incomplete_row("王五", bounds=_ROW_C)
        )
        after_rows = (
            _incomplete_row("李四", bounds=_ROW_A)
            + _incomplete_row("王五", bounds=_ROW_B)
        )
        device, result = _run(
            [_list_xml(rows), _menu_xml(delete="single"), _dialog_xml(),
             _list_xml(after_rows)],
            ConversationRef(company="示例公司", contact="张三"),
        )
        self.assertEqual(result.status, "unknown")
        self.assertEqual(result.reason, "anchor_missing")
        self.assertEqual(result.confirm_clicks, 1)
        self.assertTrue(result.effect_may_have_occurred)

    def test_farther_anchor_missing_after_delete_stays_unknown(self) -> None:
        """更远的完整身份锚点在删除后也消失时仍无法证明，保持 unknown。"""

        before_rows = (
            _row("c-1", "张三", bounds=_ROW_A)
            + _incomplete_row("李四", bounds=_ROW_B)
            + _row("c-3", "王五", bounds=_ROW_C)
        )
        device, result = _run(
            [_list_xml(before_rows), _menu_xml(delete="single"), _dialog_xml(),
             _list_xml(_incomplete_row("李四", bounds=_ROW_A))],
            ConversationRef(company="示例公司", contact="张三"),
        )
        self.assertEqual(result.status, "unknown")
        self.assertEqual(result.reason, "anchor_missing")
        self.assertEqual(result.confirm_clicks, 1)
        self.assertTrue(result.effect_may_have_occurred)

    def test_before_snapshot_skips_one_page_read_and_screenshot(self) -> None:
        """传入刚消费的列表视口时，只少一次整页 dump 与截图，删除判定不变。"""

        ref = ConversationRef(company="示例公司", contact="张三")
        snapshots = [
            _list_xml(_three_rows()), _menu_xml(delete="single"),
            _dialog_xml(), _list_xml(_three_rows(include_a=False)),
        ]

        baseline_device, baseline = _run(list(snapshots), ref)
        reuse_device, reused = _run(list(snapshots), ref, before=_before_view())

        self.assertEqual(baseline.status, "deleted")
        self.assertEqual(reused.status, "deleted")
        self.assertEqual(reused.confirm_clicks, 1)
        # 阶段 1 的整页读取与截图被跳过，恰好各少一次；前台守卫与其它阶段仍执行。
        self.assertEqual(
            _count(baseline_device, "dump_ui") - _count(reuse_device, "dump_ui"), 1,
        )
        self.assertEqual(
            _count(baseline_device, "screenshot") - _count(reuse_device, "screenshot"), 1,
        )
        self.assertEqual(
            _count(reuse_device, "foreground"), _count(baseline_device, "foreground"),
        )
        self.assertEqual(_count(reuse_device, "long_press"), 1)
        self.assertEqual(_count(reuse_device, "tap"), 2)
        # 屏幕尺寸读取在单个实例内缓存：长按与两次点击只读一次，不再各读一次。
        self.assertEqual(_count(baseline_device, "get_screen_size"), 1)
        self.assertEqual(_count(reuse_device, "get_screen_size"), 1)
        self.assertEqual(reused.before.page.kind, PageKind.MESSAGES)
        self.assertEqual(reused.before.screenshot, b"PNG")

    def test_before_foreground_mismatch_returns_zero_click(self) -> None:
        """复用快照前的前台守卫要求同包同 Activity，不符时零点返回 unsupported_page。"""

        ref = ConversationRef(company="示例公司", contact="张三")
        snapshots = [
            _list_xml(_three_rows()), _menu_xml(delete="single"),
            _dialog_xml(), _list_xml(_three_rows(include_a=False)),
        ]
        cases = (
            ("package", _before_view(), [("com.other.app", ".MainActivity")]),
            ("activity", _before_view(activity=".OtherActivity"), None),
        )
        for name, before, foregrounds in cases:
            with self.subTest(name=name):
                device, result = _run(
                    list(snapshots), ref, before=before, foregrounds=foregrounds,
                )
                self.assertEqual(result.status, "not_performed")
                self.assertEqual(result.reason, "unsupported_page")
                self.assertEqual(result.confirm_clicks, 0)
                self.assertFalse(result.effect_may_have_occurred)
                self.assertEqual(_count(device, "dump_ui"), 0)
                self.assertEqual(_count(device, "screenshot"), 0)
                self.assertEqual(_count(device, "long_press"), 0)
                self.assertEqual(_count(device, "tap"), 0)

    def test_without_usable_before_keeps_full_page_read(self) -> None:
        """未传或不满足复用条件的 before 保持原完整读取行为，不抛错也不跳过读取。"""

        ref = ConversationRef(company="示例公司", contact="张三")
        snapshots = [
            _list_xml(_three_rows()), _menu_xml(delete="single"),
            _dialog_xml(), _list_xml(_three_rows(include_a=False)),
        ]
        unusable = (
            ("missing", None),
            ("wrong_page", ListPage(
                items=(),
                page=PageState(kind=PageKind.CHAT, package="com.hpbr.bosszhipin"),
                ui_xml=_list_xml(_three_rows()),
            )),
            ("blank_xml", _before_view(xml="   ")),
        )
        for name, before in unusable:
            with self.subTest(name=name):
                device, result = _run(list(snapshots), ref, before=before)
                self.assertEqual(result.status, "deleted")
                self.assertEqual(result.confirm_clicks, 1)
                self.assertEqual(_count(device, "dump_ui"), 4)
                self.assertEqual(_count(device, "screenshot"), 4)

    def test_cleanup_delete_audit_hash_is_stable_and_contains_no_identity_text(self) -> None:
        """清理删除记录仅持久化稳定身份摘要，扫描 JSON 不含明文身份字段。"""

        class Actions:
            """返回零副作用删除结论，供清理审计记录层使用。"""

            def __init__(self) -> None:
                self.calls = 0

            def delete_conversation(self, ref, *, timeout_s, before=None):
                """记录实际取得 lease 的派发次数并返回合成放弃结果。"""
                self.calls += 1
                return DeleteConversationResult(
                    status="not_performed", reason="synthetic", target_key=None,
                    page_before=None, page_after=None, before=None, menu=None,
                    confirmation=None, after=None, confirm_clicks=0,
                    effect_may_have_occurred=False,
                )

        class Writer:
            """模拟证据写入器；该路径不生成设备证据文件。"""

            def capture(self, action):
                """无证据引用地返回合成删除结果。"""
                return None

        connection = open_db(":memory:")
        self.addCleanup(connection.close)
        operation_id = "op-cleanup-audit-hash"
        insert_operation(connection, OperationRecord(
            operation_id=operation_id, platform="boss", workflow_id="message_cleanup",
            started_at="2026-12-12T10:00:00+08:00",
        ))
        connection.commit()
        run_context = RunContext(connection=connection, operation_id=operation_id, max_seconds=30)
        actions = Actions()
        deadline = time.monotonic() + 20
        cutoff = datetime(2026, 12, 5, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
        identity_keys = (
            ("fields", "合成星河公司", "虚构联系人甲"),
            ("fields", "合成晨光公司", "虚构联系人甲"),
            ("job", "虚构联系人甲", "合成算法职位"),
            ("job", "虚构联系人甲", "合成数据职位"),
        )

        outcomes = []
        from workflows import records
        from workflows.boss import message_cleanup as message_cleanup_workflow

        with patch("workflows.records.reserve_message_cleanup", wraps=records.reserve_message_cleanup) as reserve:
            for key in (identity_keys[0], identity_keys[0], identity_keys[1], identity_keys[2], identity_keys[3]):
                outcomes.append(message_cleanup_workflow._reserve_and_delete(
                    run_context, actions, ConversationRef(contact=key[-1]), key=key,
                    deadline=deadline, cleanup_days=7, cutoff=cutoff, writer=Writer(),
                )[0])

        rows = connection.execute(
            "SELECT subject_key, decision_value FROM workflow_decisions "
            "WHERE workflow_id = 'message_cleanup' ORDER BY id"
        ).fetchall()
        self.assertEqual(len(rows), 4)
        expected_keys = [
            f"{key[0]}:{hashlib.sha256('|'.join(key).encode('utf-8')).hexdigest()[:32]}"
            for key in identity_keys
        ]
        self.assertEqual([row["subject_key"] for row in rows], expected_keys)
        self.assertEqual(outcomes, ["not_performed"] * 5)
        self.assertEqual(
            [call.kwargs["subject_key"] for call in reserve.call_args_list[:2]],
            [expected_keys[0], expected_keys[0]],
        )
        self.assertNotEqual(expected_keys[0], expected_keys[1])
        self.assertNotEqual(expected_keys[2], expected_keys[3])
        self.assertEqual(actions.calls, 4)
        identity_text = (
            "合成星河公司", "合成晨光公司", "虚构联系人甲", "合成算法职位", "合成数据职位",
        )
        for row, key in zip(rows, identity_keys):
            payload = json.loads(row["decision_value"])
            scan = payload["payload"]
            digest = hashlib.sha256("|".join(key).encode("utf-8")).hexdigest()[:32]
            self.assertEqual(scan["scan_subject_digest"], digest)
            self.assertEqual(scan["identity_kind"], key[0])
            self.assertFalse(any(value in row["decision_value"] for value in identity_text))


if __name__ == "__main__":
    unittest.main()
