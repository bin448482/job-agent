"""验证 B4 会话删除动作的唯一目标重定位、单次确认、结果核验与零重试合同。"""

from __future__ import annotations

import tempfile
import unittest

from actions.boss import (
    BossActions,
    ConversationRef,
    DeleteConversationResult,
    PageKind,
)
from actions.device.interface import DeviceError, DeviceKey, ForegroundApp, ScreenSize
from actions.device.trace import TraceContext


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

# 各合成浮层变体根节点的外框；真机浮层 xml 根节点 bounds 即弹出层外框。
_MENU_SURFACES = {
    "single": "[340,560][740,800]",
    "double": "[340,560][740,920]",
    "wrapped": "[340,560][740,800]",
    "misplaced": "[800,560][1000,800]",
    "far_vertical": "[340,1400][740,1640]",
    "none": "[340,560][740,680]",
}


def _row(
    conversation_id: str,
    contact: str,
    *,
    company: str = "示例公司",
    job: str = "后端工程师",
    bounds: str = _ROW_A,
    extra: str = "",
) -> str:
    """构造一条带稳定 ID、联系人、时间与预览的合成会话行。"""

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


def _list_xml(rows: str) -> str:
    """把会话行包裹进唯一 RecyclerView 的合成消息列表页。"""

    return (
        '<hierarchy bounds="[0,0][1080,2400]">'
        '<node resource-id="tv_filter" text="筛选" clickable="true" bounds="[859,383][1025,457]"/>'
        '<node class="androidx.recyclerview.widget.RecyclerView" resource-id="recyclerView" '
        'scrollable="true" bounds="[0,370][1080,2218]">' + rows + '</node></hierarchy>'
    )


def _three_rows(*, include_a: bool = True) -> str:
    """构造 A/B/C 三行列表；include_a 控制目标行 A 是否仍存在。"""

    rows = ""
    if include_a:
        rows += _row("c-1", "张三", bounds=_ROW_A)
    rows += _row("c-2", "李四", bounds=_ROW_B)
    rows += _row("c-3", "王五", bounds=_ROW_C)
    return rows


def _menu_options(*, delete: str = "single") -> str:
    """构造浮层选项节点，覆盖单个/多个/缺项/容器/错位等定位变体。"""

    if delete == "single":
        return (
            f'<node class="android.widget.TextView" resource-id="tv_option" text="置顶消息" '
            f'clickable="true" bounds="{_MENU_PIN}"/>'
            f'<node class="android.widget.TextView" resource-id="tv_option" text="删除消息" '
            f'clickable="true" bounds="{_MENU_DELETE}"/>'
        )
    if delete == "double":
        return (
            f'<node resource-id="tv_option" text="置顶消息" clickable="true" bounds="{_MENU_PIN}"/>'
            f'<node resource-id="tv_option" text="删除消息" clickable="true" bounds="{_MENU_DELETE}"/>'
            '<node resource-id="tv_option" text="删除消息" clickable="true" bounds="[340,800][740,920]"/>'
        )
    if delete == "wrapped":
        # 文本不可点击、外层容器可点击：按最近可点击祖先应解析到容器边界。
        return (
            f'<node resource-id="option_row" clickable="true" bounds="{_MENU_PIN}">'
            '<node resource-id="tv_option" text="置顶消息" bounds="[360,580][720,660]"/></node>'
            f'<node resource-id="option_row" clickable="true" bounds="{_MENU_DELETE}">'
            '<node resource-id="tv_option" text="删除消息" bounds="[360,700][720,780]"/></node>'
        )
    if delete == "misplaced":
        # 浮层横向范围不含目标行中心 x=540：几何不匹配，不点击。
        return (
            '<node resource-id="tv_option" text="置顶消息" clickable="true" bounds="[800,560][1000,680]"/>'
            '<node resource-id="tv_option" text="删除消息" clickable="true" bounds="[800,680][1000,800]"/>'
        )
    if delete == "far_vertical":
        # 浮层纵向远离目标行 A（下沿 555）：几何不匹配，不点击。
        return (
            '<node resource-id="tv_option" text="置顶消息" clickable="true" bounds="[340,1400][740,1520]"/>'
            '<node resource-id="tv_option" text="删除消息" clickable="true" bounds="[340,1520][740,1640]"/>'
        )
    # none：只有“置顶消息”，缺少“删除消息”。
    return (
        f'<node resource-id="tv_option" text="置顶消息" clickable="true" bounds="{_MENU_PIN}"/>'
    )


def _menu_xml(*, delete: str = "single", surface: str | None = None) -> str:
    """构造长按后列表行仍在、浮层作为覆盖兄弟节点的消息页。

    根节点 bounds 取弹出层外框 surface（缺省按变体给出），而非全屏 hierarchy；
    列表与筛选节点仅用于合成页面识别，不参与浮层几何绑定。
    """

    bounds = surface or _MENU_SURFACES[delete]
    return (
        f'<hierarchy bounds="{bounds}">'
        '<node resource-id="tv_filter" text="筛选" clickable="true" bounds="[859,383][1025,457]"/>'
        '<node class="androidx.recyclerview.widget.RecyclerView" resource-id="recyclerView" '
        'scrollable="true" bounds="[0,370][1080,2218]">' + _three_rows() + '</node>'
        + _menu_options(delete=delete) + '</hierarchy>'
    )


def _menu_only_xml(*, delete: str = "single", surface: str | None = None) -> str:
    """模拟实机浮层独占 UI：列表行节点消失，仅剩筛选栏/列表容器与浮层选项。"""

    bounds = surface or _MENU_SURFACES[delete]
    return (
        f'<hierarchy bounds="{bounds}">'
        '<node resource-id="tv_filter" text="筛选" clickable="true" bounds="[859,383][1025,457]"/>'
        '<node text="全部" bounds="[0,470][120,520]"/>'
        '<node text="未读" bounds="[130,470][250,520]"/>'
        '<node text="已读" bounds="[260,470][380,520]"/>'
        '<node class="androidx.recyclerview.widget.RecyclerView" resource-id="recyclerView" '
        'bounds="[0,370][1080,2218]"/>'
        + _menu_options(delete=delete) + '</hierarchy>'
    )


def _real_list_xml(*, include_target: bool = True) -> str:
    """构造实机几何的消息列表：目标行 [0,615][1080,825]，长按点 x=540。"""

    rows = ""
    if include_target:
        rows += _row("c-1", "张三", bounds=_REAL_TARGET_ROW)
    rows += _row("c-2", "李四", bounds=_REAL_NEIGHBOR_ROW)
    return _list_xml(rows)


def _real_menu_xml() -> str:
    """构造实机几何浮层：根节点 bounds 为外框，两个选项内缩留出 padding。"""

    return (
        f'<hierarchy bounds="{_REAL_SURFACE}">'
        '<node resource-id="tv_filter" text="筛选" clickable="true" bounds="[859,383][1025,457]"/>'
        '<node text="全部" bounds="[0,470][120,520]"/>'
        '<node text="未读" bounds="[130,470][250,520]"/>'
        '<node text="已读" bounds="[260,470][380,520]"/>'
        '<node class="androidx.recyclerview.widget.RecyclerView" resource-id="recyclerView" '
        'bounds="[0,370][1080,2218]"/>'
        f'<node class="android.widget.TextView" resource-id="tv_option" text="置顶消息" '
        f'clickable="true" bounds="{_REAL_PIN}"/>'
        f'<node class="android.widget.TextView" resource-id="tv_option" text="删除消息" '
        f'clickable="true" bounds="{_REAL_DELETE}"/>'
        '</hierarchy>'
    )


def _dialog_xml(
    *,
    title: str = "温馨提示",
    body: str = "确认删除与 张三 的聊天吗？",
    cancel: bool = True,
    confirm: int = 1,
) -> str:
    """构造“温馨提示”删除确认框，支持标题/正文/按钮变体。"""

    cancel_node = (
        f'<node resource-id="btn_cancel" text="取消" clickable="true" bounds="{_CANCEL_BUTTON}"/>'
        if cancel else ""
    )
    confirm_nodes = "".join(
        f'<node resource-id="btn_confirm_{index}" text="删除" clickable="true" '
        f'bounds="[600,{1500 + index * 120}][900,{1600 + index * 120}]"/>'
        for index in range(confirm)
    )
    return (
        '<hierarchy bounds="[0,0][1080,2400]"><node class="android.app.Dialog">'
        f'<node resource-id="tv_dialog_title" text="{title}"/>'
        f'<node resource-id="tv_dialog_msg" text="{body}"/>'
        f'{cancel_node}{confirm_nodes}</node></hierarchy>'
    )


def _chat_xml() -> str:
    """构造一个已离开消息列表的合成聊天页，用于页面跳变断言。"""

    return (
        '<hierarchy bounds="[0,0][1080,2400]">'
        '<node resource-id="tv_content_text" text="你好"/>'
        '<node resource-id="mServedView" class="android.widget.EditText" bounds="[0,2100][900,2200]"/>'
        '<node resource-id="send" text="发送" clickable="true" bounds="[900,2100][1080,2200]"/>'
        '</hierarchy>'
    )


class _FakeDevice:
    """按快照序列驱动页面读取，并记录点击、长按与截图调用。"""

    def __init__(self, trace: TraceContext, snapshots: list[str]) -> None:
        """保存页面快照序列；动作会推进下标以模拟页面变化。"""

        self.trace = trace
        self.device_alias = "b4-test"
        self.snapshots = snapshots
        self.index = 0
        self.calls: list[tuple[object, ...]] = []
        self.dump_count = 0
        self.dump_error_at: int | None = None
        self.dump_error: DeviceError | None = None
        self.screenshot_error: DeviceError | None = None
        self.activity = ".MainActivity"

    def _xml(self) -> str:
        """返回当前快照 XML。"""

        return self.snapshots[min(self.index, len(self.snapshots) - 1)]

    def get_foreground_app(self, *, timeout_s: float, parent_operation_id: str | None = None) -> ForegroundApp:
        """返回 BOSS 前台并记录父操作。"""

        self.calls.append(("foreground", parent_operation_id))
        return ForegroundApp("com.hpbr.bosszhipin", self.activity)

    def dump_ui(self, *, timeout_s: float, parent_operation_id: str | None = None) -> str:
        """返回当前快照；可按调用次序注入读取失败。"""

        self.calls.append(("dump_ui", parent_operation_id))
        self.dump_count += 1
        if self.dump_count == self.dump_error_at and self.dump_error is not None:
            raise self.dump_error
        return self._xml()

    def get_screen_size(self, *, timeout_s: float, parent_operation_id: str | None = None) -> ScreenSize:
        """返回合成屏幕尺寸。"""

        return ScreenSize(1080, 2400)

    def screenshot(self, *, timeout_s: float, parent_operation_id: str | None = None) -> bytes:
        """返回合成截图字节；可注入读取失败。"""

        self.calls.append(("screenshot", parent_operation_id))
        if self.screenshot_error is not None:
            raise self.screenshot_error
        return b"PNG"

    def tap(self, x: int, y: int, *, timeout_s: float, parent_operation_id: str | None = None) -> None:
        """记录点击并推进快照。"""

        self.calls.append(("tap", x, y, parent_operation_id))
        self.index = min(self.index + 1, len(self.snapshots) - 1)

    def long_press(
        self, x: int, y: int, duration_ms: int, *, timeout_s: float,
        parent_operation_id: str | None = None,
    ) -> None:
        """记录长按参数并推进快照到浮层页。"""

        self.calls.append(("long_press", x, y, duration_ms, parent_operation_id))
        self.index = min(self.index + 1, len(self.snapshots) - 1)

    def swipe(
        self, x1: int, y1: int, x2: int, y2: int, duration_ms: int, *,
        timeout_s: float, parent_operation_id: str | None = None,
    ) -> None:
        """提供未使用的滑动接口。"""

        self.calls.append(("swipe", x1, y1, x2, y2, duration_ms, parent_operation_id))

    def press_key(self, key: DeviceKey, *, timeout_s: float, parent_operation_id: str | None = None) -> None:
        """记录按键；BACK 视为关闭浮层并推进到下一页快照。"""

        self.calls.append(("press_key", key, parent_operation_id))
        if key == DeviceKey.BACK:
            self.index = min(self.index + 1, len(self.snapshots) - 1)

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
         dump_error: DeviceError | None = None, screenshot_error: DeviceError | None = None):
    """在独立日志目录中构造假设备并执行一次删除动作。"""

    with tempfile.TemporaryDirectory() as log_dir:
        trace = TraceContext.create("b4-delete", log_dir=log_dir)
        device = _FakeDevice(trace, snapshots)
        device.dump_error_at = dump_error_at
        device.dump_error = dump_error
        device.screenshot_error = screenshot_error
        result = BossActions(device).delete_conversation(ref, timeout_s=3.0)
    return device, result


class BossCleanupTests(unittest.TestCase):
    """覆盖删除动作的成功路径、零点击放弃和可能已生效的 unknown 结果。"""

    def test_unique_target_deletes_once_and_verifies_anchor(self) -> None:
        """唯一目标经长按→删除消息→确认删除一次后，目标消失且邻近会话仍在。"""

        device, result = _run(
            [_list_xml(_three_rows()), _menu_xml(delete="single"),
             _dialog_xml(), _list_xml(_three_rows(include_a=False))],
            ConversationRef(stable_id="c-1", contact="张三"),
        )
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
        # 长按一次、点击删除消息一次、点击确认删除一次，恰好两个 tap。
        self.assertEqual([call[0] for call in device.calls].count("long_press"), 1)
        self.assertEqual(_tap_positions(device).count(_CONFIRM_CENTER), 1)

    def test_missing_target_returns_zero_click_not_performed(self) -> None:
        """列表中没有目标身份时不长按、不点击。"""

        device, result = _run(
            [_list_xml(_three_rows())],
            ConversationRef(stable_id="c-9", contact="赵六"),
        )
        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.reason, "target_unavailable")
        self.assertEqual(result.confirm_clicks, 0)
        self.assertFalse(result.effect_may_have_occurred)
        self.assertEqual(_tap_positions(device), [])
        self.assertFalse(any(call[0] == "long_press" for call in device.calls))

    def test_duplicate_identity_is_ambiguous_without_click(self) -> None:
        """两行暴露相同稳定 ID 时按歧义放弃，零点击零长按。"""

        rows = _row("c-1", "张三", bounds=_ROW_A) + _row("c-1", "张三", bounds=_ROW_B)
        device, result = _run(
            [_list_xml(rows)], ConversationRef(stable_id="c-1", contact="张三"),
        )
        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.reason, "target_ambiguous")
        self.assertEqual(result.confirm_clicks, 0)
        self.assertEqual(_tap_positions(device), [])
        self.assertFalse(any(call[0] == "long_press" for call in device.calls))

    def test_incomplete_identity_returns_before_any_device_action(self) -> None:
        """缺少稳定 ID 且字段不完整时在读取设备前放弃。"""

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
            ConversationRef(stable_id="c-1", contact="张三"),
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
        """实机几何：press_x=540 落在弹出层外框内、但在内缩选项左侧，仍成功删除。

        目标行 [0,615][1080,825]、外框 [540,825][955,1101]、选项左边界 557；
        旧逻辑拿选项并集当外框会因 17px padding 误判 menu_identity_mismatch。
        """

        device, result = _run(
            [_real_list_xml(), _real_menu_xml(),
             _dialog_xml(), _real_list_xml(include_target=False)],
            ConversationRef(stable_id="c-1", contact="张三"),
        )
        self.assertEqual(result.status, "deleted")
        self.assertIsNone(result.reason)
        self.assertEqual(result.confirm_clicks, 1)
        self.assertFalse(result.effect_may_have_occurred)
        self.assertEqual(result.page_before.kind, PageKind.MESSAGES)
        # 长按一次目标行中心，删除项按内缩选项中心点击一次，确认一次。
        self.assertIn(("long_press", 540, 720, 850), [call[:4] for call in device.calls])
        self.assertEqual(_tap_positions(device)[0], _REAL_DELETE_CENTER)
        self.assertEqual(_tap_positions(device).count(_CONFIRM_CENTER), 1)
        self.assertEqual(_back_count(device), 0)

    def test_menu_missing_delete_option_backs_out_and_keeps_target(self) -> None:
        """浮层缺少“删除消息”时按一次 BACK 关闭并回到仍有目标的列表。"""

        device, result = _run(
            [_list_xml(_three_rows()), _menu_xml(delete="none"),
             _list_xml(_three_rows())],
            ConversationRef(stable_id="c-1", contact="张三"),
        )
        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.reason, "menu_unavailable")
        self.assertEqual(result.confirm_clicks, 0)
        self.assertEqual(_tap_positions(device), [])
        self.assertEqual([call[0] for call in device.calls].count("long_press"), 1)
        self.assertEqual(_back_count(device), 1)

    def test_menu_multiple_delete_options_backs_out(self) -> None:
        """浮层出现多个“删除消息”项时放弃并关闭浮层，不点击任一项。"""

        device, result = _run(
            [_list_xml(_three_rows()), _menu_xml(delete="double"),
             _list_xml(_three_rows())],
            ConversationRef(stable_id="c-1", contact="张三"),
        )
        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.reason, "menu_ambiguous")
        self.assertEqual(_tap_positions(device), [])
        self.assertEqual(_back_count(device), 1)

    def test_wrapped_delete_option_resolves_to_clickable_container(self) -> None:
        """删除项文本不可点击、外层容器可点击时，按最近可点击祖先点击容器中心。"""

        device, result = _run(
            [_list_xml(_three_rows()), _menu_xml(delete="wrapped"),
             _dialog_xml(), _list_xml(_three_rows(include_a=False))],
            ConversationRef(stable_id="c-1", contact="张三"),
        )
        self.assertEqual(result.status, "deleted")
        self.assertEqual(result.confirm_clicks, 1)
        # 第一次 tap 落在容器中心，不是不可点击文本本身。
        self.assertEqual(_tap_positions(device)[0], _MENU_DELETE_CENTER)

    def test_menu_geometry_mismatch_backs_out_without_click(self) -> None:
        """浮层外框与目标行几何不符时按位置不符放弃并关闭浮层，绝不点击删除。

        覆盖横向偏离、纵向过远、全屏 hierarchy 外框和菜单项越出外框四种变体。
        """

        cases = {
            "misplaced": _menu_xml(delete="misplaced"),
            "far_vertical": _menu_xml(delete="far_vertical"),
            "full_screen": _menu_xml(delete="single", surface="[0,0][1080,2400]"),
            "option_outside_surface": _menu_xml(
                delete="single", surface="[340,560][740,680]"
            ),
            "surface_without_bounds": (
                '<hierarchy><node resource-id="tv_filter" text="筛选" clickable="true" '
                'bounds="[859,383][1025,457]"/>'
                '<node class="androidx.recyclerview.widget.RecyclerView" '
                'resource-id="recyclerView" bounds="[0,370][1080,2218]">' + _three_rows()
                + '</node>' + _menu_options(delete="single") + '</hierarchy>'
            ),
        }
        for name, menu_xml in cases.items():
            with self.subTest(geometry=name):
                device, result = _run(
                    [_list_xml(_three_rows()), menu_xml,
                     _list_xml(_three_rows())],
                    ConversationRef(stable_id="c-1", contact="张三"),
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
            ConversationRef(stable_id="c-1", contact="张三"),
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
            ConversationRef(stable_id="c-1", contact="张三"),
        )
        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.reason, "menu_close_unconfirmed")
        self.assertEqual(_tap_positions(device), [])
        self.assertEqual(_back_count(device), 1)

    def test_dialog_title_mismatch_does_not_click_delete(self) -> None:
        """确认框标题不是“温馨提示”时放弃，绝不点击删除。"""

        device, result = _run(
            [_list_xml(_three_rows()), _menu_xml(delete="single"),
             _dialog_xml(title="提示")],
            ConversationRef(stable_id="c-1", contact="张三"),
        )
        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.reason, "title_missing")
        self.assertEqual(result.confirm_clicks, 0)
        self.assertEqual(_tap_positions(device).count(_CONFIRM_CENTER), 0)

    def test_dialog_body_missing_pattern_is_not_performed(self) -> None:
        """正文缺少“确认删除与…的聊天吗？”句式时放弃。"""

        device, result = _run(
            [_list_xml(_three_rows()), _menu_xml(delete="single"),
             _dialog_xml(body="确定要删除吗")],
            ConversationRef(stable_id="c-1", contact="张三"),
        )
        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.reason, "body_missing")
        self.assertEqual(result.confirm_clicks, 0)

    def test_dialog_contact_mismatch_is_not_performed(self) -> None:
        """正文点名的联系人与目标不一致时视为身份不符，不点击删除。"""

        device, result = _run(
            [_list_xml(_three_rows()), _menu_xml(delete="single"),
             _dialog_xml(body="确认删除与 李四 的聊天吗？")],
            ConversationRef(stable_id="c-1", contact="张三"),
        )
        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.reason, "contact_mismatch")
        self.assertEqual(result.confirm_clicks, 0)

    def test_dialog_without_cancel_button_is_not_performed(self) -> None:
        """确认框缺少“取消”按钮时放弃，避免只剩删除项的误触。"""

        device, result = _run(
            [_list_xml(_three_rows()), _menu_xml(delete="single"),
             _dialog_xml(cancel=False)],
            ConversationRef(stable_id="c-1", contact="张三"),
        )
        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.reason, "buttons_mismatch")
        self.assertEqual(result.confirm_clicks, 0)

    def test_dialog_with_duplicate_confirm_buttons_is_not_performed(self) -> None:
        """出现多个“删除”按钮时视为歧义，放弃且不点击。"""

        device, result = _run(
            [_list_xml(_three_rows()), _menu_xml(delete="single"),
             _dialog_xml(confirm=2)],
            ConversationRef(stable_id="c-1", contact="张三"),
        )
        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.reason, "buttons_mismatch")
        self.assertEqual(result.confirm_clicks, 0)

    def test_target_still_present_after_delete_is_unknown_with_effect(self) -> None:
        """点击删除后目标行仍在，返回可能已生效的 unknown 且不重试。"""

        device, result = _run(
            [_list_xml(_three_rows()), _menu_xml(delete="single"),
             _dialog_xml(), _list_xml(_three_rows(include_a=True))],
            ConversationRef(stable_id="c-1", contact="张三"),
        )
        self.assertEqual(result.status, "unknown")
        self.assertEqual(result.reason, "target_still_present")
        self.assertEqual(result.confirm_clicks, 1)
        self.assertTrue(result.effect_may_have_occurred)
        self.assertEqual(_tap_positions(device).count(_CONFIRM_CENTER), 1)

    def test_page_change_after_confirm_is_unknown_with_effect(self) -> None:
        """点击删除后离开消息列表返回 unknown，确认只点击一次不重试。"""

        device, result = _run(
            [_list_xml(_three_rows()), _menu_xml(delete="single"),
             _dialog_xml(), _chat_xml()],
            ConversationRef(stable_id="c-1", contact="张三"),
        )
        self.assertEqual(result.status, "unknown")
        self.assertEqual(result.reason, "left_messages")
        self.assertEqual(result.confirm_clicks, 1)
        self.assertTrue(result.effect_may_have_occurred)
        self.assertEqual(_tap_positions(device).count(_CONFIRM_CENTER), 1)

    def test_read_failure_after_confirm_preserves_unknown_effect(self) -> None:
        """确认点击后重读失败返回 unknown，保留可能已生效标记且不重放。"""

        device, result = _run(
            [_list_xml(_three_rows()), _menu_xml(delete="single"),
             _dialog_xml(), _list_xml(_three_rows(include_a=False))],
            ConversationRef(stable_id="c-1", contact="张三"),
            dump_error_at=4,
            dump_error=DeviceError(operation="dump_ui", reason="disconnected", operation_id="dev-1"),
        )
        self.assertEqual(result.status, "unknown")
        self.assertEqual(result.reason, "disconnected")
        self.assertEqual(result.confirm_clicks, 1)
        self.assertTrue(result.effect_may_have_occurred)
        self.assertEqual(_tap_positions(device).count(_CONFIRM_CENTER), 1)

    def test_reordered_list_without_anchor_is_unknown(self) -> None:
        """目标消失但删除前邻近会话也一起消失时，无法证明是该次删除，返回 unknown。"""

        only_c = _list_xml(_row("c-3", "王五", bounds=_ROW_C))
        device, result = _run(
            [_list_xml(_three_rows()), _menu_xml(delete="single"),
             _dialog_xml(), only_c],
            ConversationRef(stable_id="c-1", contact="张三"),
        )
        self.assertEqual(result.status, "unknown")
        self.assertEqual(result.reason, "anchor_missing")
        self.assertEqual(result.confirm_clicks, 1)
        self.assertTrue(result.effect_may_have_occurred)


if __name__ == "__main__":
    unittest.main()
