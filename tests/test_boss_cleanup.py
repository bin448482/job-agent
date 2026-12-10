"""验证 B4 会话删除动作的唯一目标重定位、单次确认、结果核验与零重试合同。"""

from __future__ import annotations

import re
import tempfile
import unittest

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


def _real_menu_xml() -> str:
    """构造实机层级浮层：hierarchy 无 bounds，外框在首个 FrameLayout，选项内缩留 padding。"""

    options = (
        _option_item("置顶消息", _REAL_PIN)
        + _option_item("删除消息", _REAL_DELETE)
    )
    return (
        '<hierarchy rotation="0">'
        '<node resource-id="tv_filter" text="筛选" clickable="true" bounds="[859,383][1025,457]"/>'
        '<node text="全部" bounds="[0,470][120,520]"/>'
        '<node text="未读" bounds="[130,470][250,520]"/>'
        '<node text="已读" bounds="[260,470][380,520]"/>'
        '<node class="androidx.recyclerview.widget.RecyclerView" resource-id="recyclerView" '
        'bounds="[0,370][1080,2218]"/>'
        + _popup_wrapper(_REAL_SURFACE, options) + '</hierarchy>'
    )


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


def _incomplete_row(contact: str, *, bounds: str) -> str:
    """构造缺稳定 ID、公司与职位的邻行：身份字段不足，不能作为删除锚点。"""

    return (
        f'<node class="android.view.ViewGroup" resource-id="conversation_row" '
        f'clickable="true" bounds="{bounds}">'
        f'<node resource-id="tv_name" text="{contact}" bounds="{bounds}"/>'
        '<node resource-id="tv_msg" text="合成预览" bounds="[228,462][888,514]"/>'
        '<node resource-id="tv_time_v2" text="10:20" bounds="[888,466][1025,511]"/>'
        '</node>'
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


# 2026-12-09 实机布局：cl_container 只包标题+正文，按钮在下方独立 btn_container_view/ll_buttons。
_PROP_BELOW_CONTAINER = "[96,964][984,1161]"
_PROP_BELOW_BAR = "[96,1227][984,1392]"
_PROP_BELOW_CANCEL = "[140,1227][518,1348]"
_PROP_BELOW_CONFIRM = "[562,1227][940,1348]"
_PROP_BELOW_CONFIRM_CENTER = (751, 1287)


def _proprietary_confirm_below_xml() -> str:
    """构造按钮栏位于 cl_container 下方独立容器（2026-12-09 实机布局）的专有确认框。"""

    return (
        '<hierarchy bounds="[0,0][1080,2400]">'
        '<node class="android.widget.FrameLayout">'
        '<node class="android.widget.LinearLayout" bounds="[96,964][984,1392]">'
        f'<node resource-id="{_PROP_PKG}cl_container" bounds="{_PROP_BELOW_CONTAINER}">'
        f'<node resource-id="{_PROP_PKG}tv_title" text="温馨提示" bounds="[151,1019][351,1087]"/>'
        '<node class="androidx.recyclerview.widget.RecyclerView" bounds="[151,1109][929,1161]">'
        f'<node resource-id="{_PROP_PKG}tv_content" text="确认删除与 张三 的聊天吗？" '
        'bounds="[151,1109][929,1161]"/></node></node>'
        f'<node resource-id="{_PROP_PKG}btn_container_view" bounds="{_PROP_BELOW_BAR}">'
        f'<node resource-id="{_PROP_PKG}ll_buttons" bounds="{_PROP_BELOW_BAR}">'
        f'<node resource-id="{_PROP_PKG}btn_cancel" text="取消" clickable="true" '
        f'bounds="{_PROP_BELOW_CANCEL}"/>'
        f'<node resource-id="{_PROP_PKG}btn_confirm" text="删除" clickable="true" '
        f'bounds="{_PROP_BELOW_CONFIRM}"/>'
        '</node></node></node></node></hierarchy>'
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
        # 可选的逐次前台序列（包名, Activity），用于覆盖长按前后前台不一致。
        self.foregrounds: list[tuple[str, str]] | None = None

    def _xml(self) -> str:
        """返回当前快照 XML。"""

        return self.snapshots[min(self.index, len(self.snapshots) - 1)]

    def get_foreground_app(self, *, timeout_s: float, parent_operation_id: str | None = None) -> ForegroundApp:
        """返回 BOSS 前台并记录父操作；有前台序列时按当前下标返回。"""

        self.calls.append(("foreground", parent_operation_id))
        if self.foregrounds is not None:
            package, activity = self.foregrounds[min(self.index, len(self.foregrounds) - 1)]
            return ForegroundApp(package, activity)
        return ForegroundApp("com.hpbr.bosszhipin", self.activity)

    def dump_ui(self, *, timeout_s: float, parent_operation_id: str | None = None) -> str:
        """返回当前快照；可按调用次序注入读取失败。"""

        self.calls.append(("dump_ui", parent_operation_id))
        self.dump_count += 1
        if self.dump_count == self.dump_error_at and self.dump_error is not None:
            raise self.dump_error
        return self._xml()

    def get_screen_size(self, *, timeout_s: float, parent_operation_id: str | None = None) -> ScreenSize:
        """返回合成屏幕尺寸并记录调用，供缓存回归计数。"""

        self.calls.append(("get_screen_size", parent_operation_id))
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
         dump_error: DeviceError | None = None, screenshot_error: DeviceError | None = None,
         foregrounds: list[tuple[str, str]] | None = None,
         before: ListPage[ConversationSummary] | None = None):
    """在独立日志目录中构造假设备并执行一次删除动作。"""

    with tempfile.TemporaryDirectory() as log_dir:
        trace = TraceContext.create("b4-delete", log_dir=log_dir)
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

    page = PageState(
        kind=PageKind.MESSAGES, package="com.hpbr.bosszhipin", activity=activity,
    )
    return ListPage(
        items=(), page=page, ui_xml=xml if xml is not None else _list_xml(_three_rows()),
        screenshot=b"PNG",
    )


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

    def test_long_press_dropped_retries_once_then_deletes(self) -> None:
        """首次长按被丢弃（页面仍是原列表）时同点重按一次并成功删除，删除点击仍仅一次。"""

        device, result = _run(
            [_list_xml(_three_rows()), _list_xml(_three_rows()),
             _menu_xml(delete="single"), _dialog_xml(),
             _list_xml(_three_rows(include_a=False))],
            ConversationRef(stable_id="c-1", contact="张三"),
        )
        self.assertEqual(result.status, "deleted")
        self.assertIsNone(result.reason)
        self.assertEqual(result.confirm_clicks, 1)
        # 首次长按未弹菜单，重按一次才弹出；确认删除仍只点击一次。
        self.assertEqual([call[0] for call in device.calls].count("long_press"), 2)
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
        """实机层级：hierarchy 无 bounds、外框在首个 FrameLayout，press_x 仍落在外框内。

        目标行 [0,615][1080,825]、外框 [540,825][955,1101]、内缩 cl_item 左边界 557；
        旧逻辑读 root bounds 得到 None 或拿选项并集当外框，都会误判 menu_identity_mismatch。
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
        self.assertIsNotNone(result.confirmation)
        # 长按一次目标行中心，删除项按内缩 cl_item 中心点击一次，确认一次。
        self.assertIn(("long_press", 540, 720, 850), [call[:4] for call in device.calls])
        self.assertEqual(_tap_positions(device)[0], _REAL_DELETE_CENTER)
        self.assertEqual(_tap_positions(device).count(_CONFIRM_CENTER), 1)
        self.assertEqual(_back_count(device), 0)

    def test_overlay_only_unknown_same_activity_deletes(self) -> None:
        """浮层独占使页面被判 UNKNOWN，但同包同 Activity 且几何通过时仍可删除。

        真实形状：长按后 hierarchy 只剩弹出层节点，通用 classifier 返回 UNKNOWN；
        长按前为 MESSAGES、前后 Activity 均为 .MainActivity，surface 与长按前行几何
        一致，因此只放行本次 overlay-only 菜单，后续仍走确认框与删除后核验。
        """

        device, result = _run(
            [_real_list_xml(), _real_overlay_only_xml(),
             _dialog_xml(), _real_list_xml(include_target=False)],
            ConversationRef(stable_id="c-1", contact="张三"),
        )
        self.assertEqual(result.status, "deleted")
        self.assertIsNone(result.reason)
        self.assertEqual(result.confirm_clicks, 1)
        self.assertFalse(result.effect_may_have_occurred)
        self.assertEqual(result.page_before.kind, PageKind.MESSAGES)
        # 长按后页面自身被判 UNKNOWN，但被 B4 overlay-only 规则局部接受。
        self.assertIsNotNone(result.menu)
        self.assertEqual(result.menu.page.kind, PageKind.UNKNOWN)
        self.assertEqual(_tap_positions(device)[0], _REAL_DELETE_CENTER)
        self.assertEqual(_tap_positions(device).count(_CONFIRM_CENTER), 1)
        self.assertEqual(_back_count(device), 0)

    def test_overlay_only_unknown_activity_mismatch_backs_out(self) -> None:
        """长按前后 Activity 不一致时即使几何一致也拒绝，零点并一次 BACK。"""

        device, result = _run(
            [_real_list_xml(), _real_overlay_only_xml(), _real_list_xml()],
            ConversationRef(stable_id="c-1", contact="张三"),
            foregrounds=[
                ("com.hpbr.bosszhipin", ".MainActivity"),
                ("com.hpbr.bosszhipin", ".OtherActivity"),
                ("com.hpbr.bosszhipin", ".MainActivity"),
            ],
        )
        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.reason, "menu_identity_mismatch")
        self.assertEqual(result.confirm_clicks, 0)
        self.assertEqual(_tap_positions(device), [])
        self.assertEqual(_back_count(device), 1)

    def test_overlay_only_unknown_package_mismatch_backs_out(self) -> None:
        """长按后前台包不同时拒绝继续，不点击菜单删除。

        `_read_page` 对非 BOSS 前台不返回 XML，因此安全路径收敛为
        page_unreadable→menu_close_unconfirmed：不按 BACK、不点击。
        """

        device, result = _run(
            [_real_list_xml(), _real_overlay_only_xml(), _real_list_xml()],
            ConversationRef(stable_id="c-1", contact="张三"),
            foregrounds=[
                ("com.hpbr.bosszhipin", ".MainActivity"),
                ("com.example.other", ".MainActivity"),
                ("com.hpbr.bosszhipin", ".MainActivity"),
            ],
        )
        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.reason, "menu_close_unconfirmed")
        self.assertEqual(result.confirm_clicks, 0)
        self.assertEqual(_tap_positions(device), [])
        self.assertEqual(_back_count(device), 0)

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
                    ConversationRef(stable_id="c-1", contact="张三"),
                )
                self.assertEqual(result.status, "not_performed")
                self.assertEqual(result.reason, reason)
                self.assertEqual(result.confirm_clicks, 0)
                self.assertEqual(_tap_positions(device), [])
                self.assertEqual(_back_count(device), 1)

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

    def test_proprietary_confirmation_unknown_same_foreground_deletes(self) -> None:
        """专有确认框经通用 classifier 判 UNKNOWN，同包同 Activity 且严格命中时点唯一删除。"""

        confirm_xml = _proprietary_confirm_xml()
        # 前提：通用页面识别把该确认框判为 UNKNOWN（无 dialog 资源/class）。
        classified = _classify_ui(
            "com.hpbr.bosszhipin", ".MainActivity", confirm_xml
        )
        self.assertEqual(classified.kind, PageKind.UNKNOWN)
        device, result = _run(
            [_real_list_xml(), _real_overlay_only_xml(),
             confirm_xml, _real_list_xml(include_target=False)],
            ConversationRef(stable_id="c-1", contact="张三"),
        )
        self.assertEqual(result.status, "deleted")
        self.assertIsNone(result.reason)
        self.assertEqual(result.confirm_clicks, 1)
        self.assertFalse(result.effect_may_have_occurred)
        self.assertEqual(result.confirmation.page.kind, PageKind.UNKNOWN)
        self.assertEqual(_tap_positions(device).count(_PROP_CONFIRM_CENTER), 1)
        self.assertEqual(_back_count(device), 0)

    def test_proprietary_confirmation_buttons_below_container_deletes(self) -> None:
        """实机布局：按钮栏在 cl_container 下方独立容器，仍唯一识别并点击删除一次。"""

        confirm_xml = _proprietary_confirm_below_xml()
        classified = _classify_ui(
            "com.hpbr.bosszhipin", ".MainActivity", confirm_xml
        )
        self.assertEqual(classified.kind, PageKind.UNKNOWN)
        device, result = _run(
            [_real_list_xml(), _real_overlay_only_xml(),
             confirm_xml, _real_list_xml(include_target=False)],
            ConversationRef(stable_id="c-1", contact="张三"),
        )
        self.assertEqual(result.status, "deleted")
        self.assertIsNone(result.reason)
        self.assertEqual(result.confirm_clicks, 1)
        self.assertEqual(
            _tap_positions(device).count(_PROP_BELOW_CONFIRM_CENTER), 1
        )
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
                    ConversationRef(stable_id="c-1", contact="张三"),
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
                    ConversationRef(stable_id="c-1", contact="张三"),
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
                    ConversationRef(stable_id="c-1", contact="张三"),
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
            ConversationRef(stable_id="c-1", contact="张三"),
        )
        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.reason, "confirmation_unavailable")
        self.assertEqual(result.confirm_clicks, 0)
        self.assertEqual(_tap_positions(device).count(_PROP_CONFIRM_CENTER), 0)

    def test_standard_dialog_still_present_alongside_proprietary_path(self) -> None:
        """标准物理弹窗（dialog 资源）仍走原 DIALOG 分支，不被专有兼容结构影响。"""

        device, result = _run(
            [_list_xml(_three_rows()), _menu_xml(delete="single"),
             _dialog_xml(), _list_xml(_three_rows(include_a=False))],
            ConversationRef(stable_id="c-1", contact="张三"),
        )
        self.assertEqual(result.status, "deleted")
        self.assertEqual(result.confirm_clicks, 1)
        self.assertEqual(result.confirmation.page.kind, PageKind.DIALOG)
        self.assertEqual(_tap_positions(device).count(_CONFIRM_CENTER), 1)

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
                ConversationRef(stable_id="c-1", contact="张三"),
                _dialog_xml(),
                _incomplete_row("李四", bounds=_ROW_A)
                + _row("c-3", "王五", bounds=_ROW_B),
            ),
            "last_row": (
                _row("c-1", "张三", bounds=_ROW_A)
                + _incomplete_row("李四", bounds=_ROW_B)
                + _row("c-3", "王五", bounds=_ROW_C),
                ConversationRef(stable_id="c-3", contact="王五"),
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
            ConversationRef(stable_id="c-1", contact="张三"),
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
            ConversationRef(stable_id="c-1", contact="张三"),
        )
        self.assertEqual(result.status, "unknown")
        self.assertEqual(result.reason, "anchor_missing")
        self.assertEqual(result.confirm_clicks, 1)
        self.assertTrue(result.effect_may_have_occurred)

    def test_before_snapshot_skips_one_page_read_and_screenshot(self) -> None:
        """传入刚消费的列表视口时，只少一次整页 dump 与截图，删除判定不变。"""

        ref = ConversationRef(stable_id="c-1", contact="张三")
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

        ref = ConversationRef(stable_id="c-1", contact="张三")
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

        ref = ConversationRef(stable_id="c-1", contact="张三")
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


if __name__ == "__main__":
    unittest.main()
