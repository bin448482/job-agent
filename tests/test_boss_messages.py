"""验证 B3 会话读取动作的离线 XML 解析、导航和边界语义。"""

from __future__ import annotations

import html
import json
import struct
import tempfile
import time
import unittest
import zlib
from dataclasses import replace
from hashlib import sha256
from functools import lru_cache
from pathlib import Path
from unittest.mock import patch

from actions.boss import (
    BossActionError,
    BossActions,
    ConversationRef,
    ConversationStartResult,
    JobRef,
    ListPage,
    PageKind,
    PageState,
    jobs,
    messages,
    shortcuts,
)
from actions.device.interface import DeviceError, DeviceKey, ForegroundApp, ScreenSize
from actions.device.trace import TraceContext
from tests.replay.conversation_fixtures import CORPUS_ROOT, catalog_frames, frame_xml


_REPLAY_MESSAGE_FRAME_ID = "3eaf8c63d3422913"


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    """编码合成 PNG 数据块及 CRC。"""

    body = kind + data
    return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)


@lru_cache(maxsize=1)
def _blank_screen_png() -> bytes:
    """创建不含角标的合成全白设备截图。"""

    width, height = 1080, 2400
    row = b"\x00" + b"\xff\xff\xff" * width
    pixels = row * height
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", header) + _png_chunk(
        b"IDAT", zlib.compress(pixels)
    ) + _png_chunk(b"IEND", b"")


def _badge_screen_png(bounds: tuple[int, int, int, int]) -> bytes:
    """创建仅在指定合成角标区域显示红色的全屏 PNG。"""

    width, height = 1080, 2400
    left, top, right, bottom = bounds
    scanlines = bytearray()
    for y in range(height):
        scanlines.append(0)
        if top <= y < bottom:
            scanlines.extend(b"\xff\xff\xff" * left)
            scanlines.extend(b"\xff\x00\x00" * (right - left))
            scanlines.extend(b"\xff\xff\xff" * (width - right))
        else:
            scanlines.extend(b"\xff\xff\xff" * width)
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", header) + _png_chunk(
        b"IDAT", zlib.compress(scanlines)
    ) + _png_chunk(b"IEND", b"")


def _messages_xml(
    *, selected: str = "全部", duplicate: bool = False, hidden_badge: bool = False,
    filter_active: bool = False,
) -> str:
    """构造带 RecyclerView 行、列表外筛选控件和系统通知的合成页面。"""

    hidden = ' visible-to-user="false"' if hidden_badge else ""
    row = (
        '<node class="android.view.ViewGroup" resource-id="conversation_row" clickable="true" '
        'bounds="[0,489][1080,700]" conversation-id="c-1">'
        '<node resource-id="badge_view" class="android.widget.FrameLayout" bounds="[55,522][193,660]"/>'
        '<node class="android.widget.TextView" resource-id="badge_overlay" text="" '
        'bounds="[149,522][193,566]"/>'
        '<node class="android.widget.TextView" resource-id="unread_badge" text="2" '
        'bounds="[149,522][193,566]"' + hidden + '/>'
        '<node resource-id="tv_name" text="张三" bounds="[228,534][500,593]"/>'
        '<node resource-id="company" text="示例公司"/><node resource-id="job" text="后端工程师"/>'
        '<node resource-id="tv_msg" text="你好，最近怎么样"/><node resource-id="tv_time_v2" text="10:20"/>'
        '</node>'
    )
    system = (
        '<node class="android.view.ViewGroup" resource-id="conversation_row" clickable="true" '
        'bounds="[0,700][1080,910]" conversation-id="system-1">'
        '<node resource-id="badge_view" class="android.widget.FrameLayout" bounds="[55,733][193,871]"/>'
        '<node resource-id="tv_name" text="通知"/><node resource-id="tv_msg" text="发布了新职位"/>'
        '<node resource-id="tv_time_v2" text="昨天"/></node>'
    )
    rows = row + system
    if duplicate:
        rows += row.replace(' conversation-id="c-1"', '').replace(
            '[0,489][1080,700]', '[0,910][1080,1120]'
        ).replace('[55,522][193,660]', '[55,943][193,1081]').replace(
            '[149,522][193,566]', '[149,943][193,987]'
        )
    label_nodes = "".join(
        f'<node resource-id="tab_{label}" text="{label}" selected="{str(label == selected).lower()}"/>'
        for label in ("全部", "未读", "已读")
    )
    filter_label = "取消筛选" if filter_active else "筛选"
    return (
        '<hierarchy bounds="[0,0][1080,2400]">'
        '<node resource-id="tab_container">' + label_nodes + '</node>'
        f'<node resource-id="tv_filter" text="{filter_label}" clickable="true" bounds="[859,383][1025,457]"/>'
        '<node class="androidx.recyclerview.widget.RecyclerView" resource-id="recyclerView" '
        'scrollable="true" bounds="[0,489][1080,2218]">' + rows + '</node></hierarchy>'
    )


def _real_structure_list_xml(
    *,
    receipt: str = "[已读]",
    include_receipt: bool = True,
    row_bounds: str = "[0,370][1080,555]",
) -> str:
    """构造与真机一致的行结构：空 badge_view 包住头像，无可校准的小角标子控件。"""

    receipt_node = (
        f'<node resource-id="iv_msg_status" text="{receipt}" bounds="[228,462][334,514]"/>'
        if include_receipt else ""
    )
    return (
        '<hierarchy bounds="[0,0][1080,2400]">'
        '<node resource-id="tab_container"><node resource-id="tab_全部" text="全部"/></node>'
        '<node resource-id="tv_filter" text="筛选" clickable="true" bounds="[859,383][1025,457]"/>'
        '<node class="androidx.recyclerview.widget.RecyclerView" resource-id="recyclerView" '
        'scrollable="true" bounds="[0,370][1080,2218]">'
        f'<node class="android.view.ViewGroup" resource-id="conversation_row" clickable="true" '
        f'bounds="{row_bounds}" conversation-id="c-real">'
        '<node resource-id="badge_view" class="android.widget.FrameLayout" bounds="[55,378][193,516]"/>'
        '<node resource-id="iv_avatar" class="android.widget.ImageView" bounds="[55,384][187,516]"/>'
        '<node resource-id="tv_name" text="合成联系人" bounds="[228,390][371,449]"/>'
        '<node resource-id="tv_position" text="合成公司 | 合成职位" bounds="[371,395][651,444]"/>'
        f'{receipt_node}'
        '<node resource-id="tv_msg" text="合成预览正文" bounds="[345,462][888,514]"/>'
        '<node resource-id="tv_time_v2" text="11月24日" bounds="[888,466][1025,511]"/>'
        '</node></node></hierarchy>'
    )


def _borderless_row_list_xml(
    *,
    row_bounds: str | None = None,
    viewport_bounds: str = "[0,900][1080,2300]",
) -> str:
    """构造真机形态的会话行：行容器可缺 bounds，姓名等子控件只覆盖窄区域。

    行内 ``tv_name`` 宽约 143px，单独作为“行”会点进窄文本区域；纵向范围由
    ``tv_name``/``tv_msg``/``tv_time_v2`` 共同构成，用于验证整行点击区域推导。
    """

    row_bounds_attr = f' bounds="{row_bounds}"' if row_bounds is not None else ""
    return (
        '<hierarchy bounds="[0,0][1080,2400]">'
        '<node resource-id="tab_container"><node resource-id="tab_全部" text="全部"/></node>'
        '<node resource-id="tv_filter" text="筛选" clickable="true" bounds="[859,383][1025,457]"/>'
        '<node class="androidx.recyclerview.widget.RecyclerView" resource-id="recyclerView" '
        f'scrollable="true" bounds="{viewport_bounds}">'
        '<node class="android.view.ViewGroup" resource-id="conversation_row" clickable="true"'
        f'{row_bounds_attr} conversation-id="c-row">'
        '<node resource-id="tv_name" text="张三" bounds="[228,955][371,1014]"/>'
        '<node resource-id="company" text="示例公司"/>'
        '<node resource-id="job" text="后端工程师"/>'
        '<node resource-id="tv_msg" text="你好" bounds="[345,1014][888,1066]"/>'
        '<node resource-id="tv_time_v2" text="11月24日" bounds="[888,960][1025,1010]"/>'
        '</node></node></hierarchy>'
    )


def _filter_panel_xml(selected: str = "全部") -> str:
    """构造有显式 selected 状态及唯一确认控件的合成筛选面板。"""

    options = "".join(
        f'<node resource-id="ll_options" clickable="true" bounds="[{x},1146][{x + 300},1254]" '
        f'selected="{str(label == selected).lower()}"><node resource-id="tv_option_name" text="{label}" '
        f'bounds="[{x},1146][{x + 300},1254]" selected="{str(label == selected).lower()}"/></node>'
        for x, label in ((55, "全部"), (385, "未读"), (716, "已读"))
    )
    return (
        '<hierarchy bounds="[0,0][1080,2400]"><node resource-id="ll_filter_container">'
        '<node resource-id="ll_msg_status">' + options + '</node>'
        '<node resource-id="btn_confirm" text="确定" clickable="true" bounds="[379,2166][1025,2287]"/>'
        '</node></hierarchy>'
    )


def _messages_with_panel_shell_xml(labels: tuple[str, ...] = ()) -> str:
    """构造列表仍在、筛选容器已展开但只渲染部分选项的动画中间态。

    真机面板动画期间列表行仍留在层级里，因此页面仍识别为消息列表；
    ``labels`` 为空表示选项尚未渲染，用它可以验证“容器出现”不等于“目标选项可用”。
    """

    options = "".join(
        f'<node resource-id="ll_options" clickable="true" bounds="[{x},1146][{x + 300},1254]">'
        f'<node resource-id="tv_option_name" text="{label}" bounds="[{x},1146][{x + 300},1254]"/></node>'
        for x, label in zip((55, 385, 716), labels)
    )
    overlay = (
        '<node resource-id="ll_filter_container"><node resource-id="ll_msg_status">'
        + options + '</node></node>'
    )
    return _messages_xml().replace("</hierarchy>", overlay + "</hierarchy>")


def _chat_xml(*, older: bool = False, conversation_id: str = "c-1", include_header: bool = True) -> str:
    """构造含方向、类型和时间的合成聊天视口。"""

    if older:
        body = (
            '<node resource-id="message_item" direction="inbound" bounds="[0,100][900,260]">'
            '<node text="较早的问题"/><node text="昨天"/></node>'
            '<node resource-id="message_item" direction="inbound" bounds="[0,280][900,440]">'
            '<node text="你好"/><node text="10:00"/></node>'
        )
    else:
        body = (
            '<node resource-id="message_item" direction="inbound" bounds="[0,100][900,260]">'
            '<node text="你好"/><node text="10:00"/></node>'
            '<node resource-id="message_item" direction="outbound" type="card" bounds="[100,300][1000,520]">'
            '<node text="职位卡片"/></node>'
        )
    header = (
        f'<node resource-id="chat_header_contact" conversation-id="{conversation_id}" text="张三"/>'
        if include_header else ""
    )
    return (
        f'<hierarchy><node text="聊天"/>' + header +
        '<node resource-id="chat_input" class="android.widget.EditText"/>'
        '<node text="发送"/>' + body + "</hierarchy>"
    )


def _send_chat_xml(
    *, input_text: str = "", outbound: tuple[str, ...] = (), contact: str = "张三",
    message_ids: tuple[str, ...] | None = None,
    company: str = "示例公司", job: str = "后端工程师", include_contact: bool = True,
    input_resource_id: str = "chat_input",
) -> str:
    """构造有可核验会话、职位、单一编辑框和发送控件的聊天页。

    ``input_resource_id`` 可改为真机聊天页的 ``editText_with_scrollbar``，
    以便占位提示按 BOSS 完整提示集合识别。
    """

    ids = message_ids or tuple(f"message-{index}" for index in range(len(outbound)))
    messages_xml = "".join(
        f'<node resource-id="message_item" data-id="{html.escape(ids[index], quote=True)}" direction="outbound" type="text">'
        f'<node text="{html.escape(text, quote=True)}"/></node>'
        for index, text in enumerate(outbound)
    )
    contact_node = (
        f'<node resource-id="chat_header_contact" conversation-id="c-1" text="{html.escape(contact, quote=True)}"/>'
        if include_contact else ""
    )
    return (
        '<hierarchy><node text="聊天"/>'
        f'{contact_node}'
        f'<node resource-id="chat_header_company" text="{html.escape(company, quote=True)}"/>'
        f'<node resource-id="chat_position" text="{html.escape(job, quote=True)}"/>'
        f'<node resource-id="{input_resource_id}" class="android.widget.EditText" text="{html.escape(input_text, quote=True)}" bounds="[0,2000][900,2150]"/>'
        '<node resource-id="btn_send" clickable="true" text="发送" bounds="[900,2000][1080,2150]"/>'
        f'{messages_xml}</hierarchy>'
    )


def _job_detail_xml(
    *, action: str = "立即沟通", title: str = "后端工程师",
    company: str = "示例公司", recruiter: str = "张三",
    boss_title: str | None = None, include_company: bool = True,
    include_recruiter: bool = True,
) -> str:
    """构造身份完整并带唯一沟通按钮的职位详情。"""

    company_node = (
        f'<node resource-id="tv_com_name" text="{html.escape(company, quote=True)}"/>'
        if include_company else ""
    )
    boss_title_node = (
        f'<node resource-id="tv_boss_title" text="{html.escape(boss_title, quote=True)}"/>'
        if boss_title is not None else ""
    )
    recruiter_node = (
        f'<node resource-id="tv_boss_name" text="{html.escape(recruiter, quote=True)}"/>'
        if include_recruiter else ""
    )
    return (
        '<hierarchy><node text="职位描述"/><node resource-id="rv_list" bounds="[0,100][1080,2200]">'
        f'<node resource-id="tv_job_name" text="{html.escape(title, quote=True)}"/>'
        f'{company_node}{boss_title_node}{recruiter_node}'
        f'<node resource-id="btn_chat" clickable="true" text="{action}" bounds="[400,1900][700,2050]"/>'
        '</node></hierarchy>'
    )


class _FakeDevice:
    """提供不触发 ADB 的页面快照和动作记录。"""

    def __init__(self, trace: TraceContext, snapshots: list[str]) -> None:
        """保存前台 BOSS 页面序列，并在动作后切换快照。"""

        self.trace = trace
        self.device_alias = "b3-test"
        self.snapshots = snapshots
        self.index = 0
        self.calls: list[tuple[object, ...]] = []
        self.dump_count = 0
        self.dump_error_at: int | None = None
        self.dump_error: DeviceError | None = None
        self.restore_error: DeviceError | None = None
        self.screenshot_error: DeviceError | None = None
        self.on_back = None
        self.screen_png = _blank_screen_png()
        self.foreground_activity = ".MainActivity"
        # 设置后按 dump 次数依次返回此序列，用于验证点击后有界读取次数。
        self.dump_snapshots: list[str] | None = None

    def _xml(self) -> str:
        """返回当前合成 XML。"""

        return self.snapshots[min(self.index, len(self.snapshots) - 1)]

    def get_foreground_app(self, *, timeout_s: float, parent_operation_id: str | None = None) -> ForegroundApp:
        """返回 BOSS 前台并记录父操作。"""

        self.calls.append(("foreground", parent_operation_id))
        return ForegroundApp("com.hpbr.bosszhipin", self.foreground_activity)

    def dump_ui(self, *, timeout_s: float, parent_operation_id: str | None = None) -> str:
        """返回当前快照；设置 ``dump_snapshots`` 时按 dump 次数依次返回。"""

        self.calls.append(("dump_ui", parent_operation_id))
        self.dump_count += 1
        if self.dump_count == self.dump_error_at and self.dump_error is not None:
            raise self.dump_error
        if self.dump_snapshots is not None:
            return self.dump_snapshots[min(self.dump_count - 1, len(self.dump_snapshots) - 1)]
        return self._xml()

    def get_screen_size(self, *, timeout_s: float, parent_operation_id: str | None = None) -> ScreenSize:
        """返回合成屏幕尺寸。"""

        return ScreenSize(1080, 2400)

    def screenshot(self, *, timeout_s: float, parent_operation_id: str | None = None) -> bytes:
        """返回合成截图，不访问真实设备。"""

        self.calls.append(("screenshot", parent_operation_id))
        if self.screenshot_error is not None:
            raise self.screenshot_error
        return self.screen_png

    def tap(self, x: int, y: int, *, timeout_s: float, parent_operation_id: str | None = None) -> None:
        """记录点击并进入下一快照。"""

        self.calls.append(("tap", x, y, parent_operation_id))
        self.index = min(self.index + 1, len(self.snapshots) - 1)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int, *, timeout_s: float, parent_operation_id: str | None = None) -> None:
        """记录滚动并进入下一快照。"""

        self.calls.append(("swipe", x1, y1, x2, y2, parent_operation_id))
        self.index = min(self.index + 1, len(self.snapshots) - 1)

    def press_key(self, key: DeviceKey, *, timeout_s: float, parent_operation_id: str | None = None) -> None:
        """记录基础按键；BACK 可通过 on_back 回调切换后续 XML 快照。"""

        self.calls.append(("press_key", key, parent_operation_id))
        if key == DeviceKey.BACK and self.on_back is not None:
            self.on_back()

    def prepare_text_input(
        self, keyboard_package: str, *, timeout_s: float, parent_operation_id: str | None = None,
    ) -> object:
        """记录临时输入法准备并返回可恢复的合成会话。"""

        self.calls.append(("prepare_text_input", keyboard_package, parent_operation_id))
        return "test-input-method-session"

    def restore_text_input(
        self, session: object, *, timeout_s: float, parent_operation_id: str | None = None,
    ) -> None:
        """记录恢复；可注入恢复失败而不接触设备。"""

        self.calls.append(("restore_text_input", session, parent_operation_id))
        if self.restore_error is not None:
            raise self.restore_error

    def input_text(
        self, text: str, *, method: str, keyboard_package: str, timeout_s: float,
        parent_operation_id: str | None = None, replace_existing: bool = False,
    ) -> None:
        """记录提交给假设备的精确文本，不将其转成按键或发送动作。"""

        self.calls.append(("input_text", text, method, keyboard_package, parent_operation_id))


class _FakeClock:
    """推进合成时钟并记录面板轮询的睡眠时长，避免测试真实等待。"""

    def __init__(self) -> None:
        """从固定起点开始计时的合成单调时钟。"""

        self.now = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        """返回当前合成单调时间。"""

        return self.now

    def sleep(self, seconds: float) -> None:
        """记录睡眠并把合成时间向前推进相同秒数。"""

        self.sleeps.append(seconds)
        self.now += seconds


def _actions(device: _FakeDevice):
    """创建使用独立日志目录的 BOSS actions 对象。"""

    from actions.boss.actions import BossActions

    return BossActions(device)


def _conversation_list_xml(
    contacts: tuple[str, ...], *, top: bool = False, bottom: bool = False,
) -> str:
    """构造含指定联系人行与可选顶/底边界的合成消息列表页。"""

    rows: list[str] = []
    for index, contact in enumerate(contacts):
        y = 489 + index * 211
        rows.append(
            '<node class="android.view.ViewGroup" resource-id="conversation_row" '
            'clickable="true" bounds="[0,{y}][1080,{ey}]" conversation-id="c-{c}">'
            '<node resource-id="tv_name" text="{c}" bounds="[228,{ny}][500,{by}]"/>'
            '<node resource-id="company" text="示例公司"/>'
            '<node resource-id="job" text="后端工程师"/>'
            '<node resource-id="tv_msg" text="你好"/><node resource-id="tv_time_v2" text="10:20"/>'
            '</node>'.format(y=y, ey=y + 211, c=contact, ny=y + 45, by=y + 104)
        )
    boundary = ""
    if top:
        boundary += '<node resource-id="tv_top" text="顶部"/>'
    if bottom:
        boundary += '<node class="android.widget.TextView" resource-id="tv_foot" text="没有更多"/>'
    return (
        '<hierarchy bounds="[0,0][1080,2400]">'
        '<node resource-id="tab_container"><node resource-id="tab_all" text="全部"/></node>'
        '<node resource-id="tv_filter" text="筛选" clickable="true" bounds="[859,383][1025,457]"/>'
        '<node class="androidx.recyclerview.widget.RecyclerView" resource-id="recyclerView" '
        'scrollable="true" bounds="[0,489][1080,2218]">' + "".join(rows) + '</node>'
        + boundary + '</hierarchy>'
    )


class BossMessagesTests(unittest.TestCase):
    """覆盖 B2 沟通发送与 B3 会话读取的事实保留和动作边界。"""

    def test_top_entry_xml_states_require_unique_known_labels(self) -> None:
        """三入口标签明确且唯一时按真实工具栏顺序分类，否则全体回退 unknown。"""

        xml = (
            '<hierarchy><node resource-id="toolbar">'
            '<node resource-id="mTextView" text="换电话" />'
            '<node resource-id="mTextView" text="换微信" />'
            '<node resource-id="mTextView" text="发简历" />'
            '</node></hierarchy>'
        )
        self.assertEqual(shortcuts.classify_top_entry_labels(xml), {
            "resume": "executable", "wechat": "executable", "phone": "executable",
        })
        requested = xml.replace('text="换微信"', 'text="请求中"')
        self.assertEqual(shortcuts.classify_top_entry_labels(requested)["wechat"], "requested")
        self.assertEqual(shortcuts.classify_top_entry_labels(xml.replace('text="换电话"', '')), {
            "resume": "unknown", "wechat": "unknown", "phone": "unknown",
        })
        self.assertEqual(shortcuts.classify_top_entry_labels(
            xml.replace('</node></hierarchy>',
                        '<node resource-id="mTextView" text="换电话" /></node></hierarchy>')),
            {"resume": "unknown", "wechat": "unknown", "phone": "unknown"})

    def test_start_conversation_verifies_job_and_distinguishes_existing_session(self) -> None:
        """核对详情和聊天身份，并把继续沟通与平台前置消息单独记录。"""

        ref = JobRef(title="后端工程师", company="示例公司", recruiter="张三")
        chat = _send_chat_xml(outbound=("平台自动招呼",))
        chat = chat.replace('direction="outbound" type="text"', 'direction="system" type="text"', 1)
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-existing-conversation", log_dir=log_dir)
            device = _FakeDevice(trace, [_job_detail_xml(action="继续沟通"), chat])
            result = BossActions(device).start_conversation(ref, timeout_s=2.0)

        self.assertEqual(result.mode, "existing_conversation")
        self.assertEqual(result.ref.contact, "张三")
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)
        self.assertEqual(result.initial_messages[0].direction, messages.MessageDirection.SYSTEM)

    def test_start_conversation_requires_dialog_confirmation(self) -> None:
        """已沟通过职位须经明确确认；聊天联系人与详情不同不再拦截沟通。"""

        dialog = (
            '<hierarchy><node resource-id="dialog" text="已沟通过"/>'
            '<node resource-id="confirm_continue" clickable="true" text="继续沟通" '
            'bounds="[300,1000][800,1200]"/></hierarchy>'
        )
        ref = JobRef(title="后端工程师", company="示例公司", recruiter="张三")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-confirm", log_dir=log_dir)
            device = _FakeDevice(trace, [_job_detail_xml(action="继续沟通"), dialog, _send_chat_xml()])
            result = BossActions(device).start_conversation(ref, timeout_s=2.0)

        self.assertEqual(result.mode, "existing_conversation")
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-contact-display", log_dir=log_dir)
            device = _FakeDevice(trace, [_job_detail_xml(), _send_chat_xml(contact="另一位联系人")])
            result = BossActions(device).start_conversation(ref, timeout_s=2.0)
        self.assertEqual(result.mode, "new_contact")
        self.assertEqual(result.ref.contact, "另一位联系人")
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)

    def test_start_conversation_shares_agency_role_and_client_company_semantics(self) -> None:
        """B2 沟通前与 B1 共用“人才经纪人”和“客户公司：”语义，代理机构不冒充公司。"""

        ref = JobRef(title="合成职位甲", company="星海客户公司", recruiter="林青")
        detail = _job_detail_xml(
            title="合成职位甲", company="客户公司：星海客户公司",
            recruiter="林青", boss_title="代理机构 • 人才经纪人",
        )
        chat = _send_chat_xml(contact="林青", company="星海客户公司", job="合成职位甲")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-agency-identity", log_dir=log_dir)
            device = _FakeDevice(trace, [detail, chat])
            result = BossActions(device).start_conversation(ref, timeout_s=2.0)

        self.assertEqual(result.mode, "new_contact")
        self.assertEqual(result.ref.contact, "林青")
        self.assertEqual(result.ref.company, "星海客户公司")
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)

    def test_start_conversation_uses_detail_display_without_list_comparison(self) -> None:
        """详情联系人/客户公司与列表不同时不再在沟通前拦截，以详情实读进入沟通。"""

        ref = JobRef(title="合成职位甲", company="星海客户公司", recruiter="林青")
        cases = (
            ("contact", "周岚", "星海客户公司", dict(
                title="合成职位甲", company="客户公司：星海客户公司",
                recruiter="周岚", boss_title="代理机构 • 人才经纪人",
            )),
            ("company", "林青", "另一家客户公司", dict(
                title="合成职位甲", company="客户公司：另一家客户公司",
                recruiter="林青", boss_title="代理机构 • 人才经纪人",
            )),
        )
        for field, contact, company, overrides in cases:
            with self.subTest(field=field), tempfile.TemporaryDirectory() as log_dir:
                detail = _job_detail_xml(**overrides)
                chat = _send_chat_xml(contact=contact, company=company, job="合成职位甲")
                trace = TraceContext.create("b2-agency-detail", log_dir=log_dir)
                device = _FakeDevice(trace, [detail, chat])
                result = BossActions(device).start_conversation(ref, timeout_s=2.0)

            self.assertEqual(result.mode, "new_contact")
            self.assertEqual(result.ref.contact, contact)
            self.assertEqual(result.ref.company, company)
            self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)

    def test_start_conversation_resolves_contact_from_verified_detail_or_chat(self) -> None:
        """列表缺招聘者时，用已核验详情招聘者补齐联系人；聊天同人时也采用该联系人。"""

        ref = JobRef(title="合成职位甲", company="星海客户公司")
        for include_contact in (False, True):
            with self.subTest(include_contact=include_contact), tempfile.TemporaryDirectory() as log_dir:
                detail = _job_detail_xml(
                    title="合成职位甲", company="星海客户公司", recruiter="林青",
                )
                chat = _send_chat_xml(
                    company="星海客户公司", job="合成职位甲",
                    contact="林青", include_contact=include_contact,
                )
                trace = TraceContext.create("b2-detail-contact", log_dir=log_dir)
                device = _FakeDevice(trace, [detail, chat])
                result = BossActions(device).start_conversation(ref, timeout_s=2.0)

            self.assertEqual(result.mode, "new_contact")
            self.assertEqual(result.ref.contact, "林青")
            self.assertEqual(result.ref.company, "星海客户公司")
            self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)

    def test_start_conversation_rejects_contact_less_success_without_verified_recruiter(self) -> None:
        """列表、详情和聊天都没有联系人时不得返回无联系人成功对象。"""

        ref = JobRef(title="合成职位甲", company="星海客户公司")
        detail = _job_detail_xml(
            title="合成职位甲", company="星海客户公司", include_recruiter=False,
        )
        chat = _send_chat_xml(
            company="星海客户公司", job="合成职位甲", include_contact=False,
        )
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-contact-unavailable", log_dir=log_dir)
            device = _FakeDevice(trace, [detail, chat])
            with self.assertRaises(BossActionError) as raised:
                BossActions(device).start_conversation(ref, timeout_s=2.0)

        self.assertEqual(raised.exception.reason, "identity_unavailable")
        self.assertTrue(raised.exception.effect_may_have_occurred)
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)

    def test_start_conversation_accepts_chat_contact_different_from_detail(self) -> None:
        """聊天联系人与详情招聘者不同时以聊天头实读联系人为准，不再拦截沟通。"""

        ref = JobRef(title="合成职位甲", company="星海客户公司")
        detail = _job_detail_xml(
            title="合成职位甲", company="星海客户公司", recruiter="林青",
        )
        chat = _send_chat_xml(
            company="星海客户公司", job="合成职位甲", contact="周岚",
        )
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-contact-display", log_dir=log_dir)
            device = _FakeDevice(trace, [detail, chat])
            result = BossActions(device).start_conversation(ref, timeout_s=2.0)

        self.assertEqual(result.mode, "new_contact")
        self.assertEqual(result.ref.contact, "周岚")
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)

    def test_send_text_verifies_exact_draft_and_new_outbound_delta_once(self) -> None:
        """保留同文历史消息，通过新增消息数量证明本轮只发送一次。"""

        greeting = "您好，我关注这个岗位。"
        chat_before = _send_chat_xml(outbound=(greeting,))
        chat_draft = _send_chat_xml(input_text=greeting, outbound=(greeting,))
        chat_after = _send_chat_xml(outbound=(greeting, greeting))
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-send-delta", log_dir=log_dir)
            device = _FakeDevice(trace, [chat_before, chat_draft, chat_after])
            result = BossActions(device).send_text(
                ConversationRef(contact="张三", company="示例公司", job="后端工程师"),
                greeting,
                keyboard_package="com.android.adbkeyboard",
                timeout_s=10.0,
                before_send=lambda: self.fail("明确全文不应调用视觉钩子"),
            )

        self.assertEqual(result.status, "performed")
        self.assertEqual(result.new_outbound_messages, 1)
        self.assertEqual(result.input_method_prepare, "prepared")
        self.assertEqual(result.input_method_restore, "restored")
        self.assertEqual(
            [call[1] for call in device.calls if call[0] == "input_text"], [greeting],
        )
        taps = [call for call in device.calls if call[0] == "tap"]
        self.assertEqual(len(taps), 2)
        self.assertEqual(taps[-1][1:3], (990, 2075))

    def test_send_text_before_send_review_blocks_send_click(self) -> None:
        """输入读回不一致且视觉兜底拒绝时不点击发送，并返回明确原因。"""

        greeting = "您好，我关注这个岗位。"
        chat_before = _send_chat_xml()
        chat_draft = _send_chat_xml(input_text="合成读回歧义")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-send-review", log_dir=log_dir)
            device = _FakeDevice(trace, [chat_before, chat_draft, chat_draft])
            result = BossActions(device).send_text(
                ConversationRef(contact="张三", company="示例公司", job="后端工程师"),
                greeting,
                keyboard_package="com.android.adbkeyboard",
                timeout_s=10.0,
                before_send=lambda: False,
            )
            taps = [call for call in device.calls if call[0] == "tap"]

        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.reason, "input_review_rejected")
        self.assertEqual(result.new_outbound_messages, 0)
        self.assertEqual([call[1] for call in device.calls if call[0] == "input_text"], [greeting])
        self.assertEqual([call[1:3] for call in taps], [(450, 2075)])

    def test_send_text_ambiguous_input_can_be_rescued_before_single_send(self) -> None:
        """读回不一致经零参视觉钩子放行，先写预留再只点一次发送并核验出站。"""

        greeting = "您好，我关注这个岗位。"
        events = []

        def rescue() -> bool:
            """模拟截图模型明确确认输入全文。"""

            events.append("rescue")
            return True

        def verified() -> bool:
            """模拟发送前预留写入成功。"""

            events.append("verified")
            return True

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-input-rescue", log_dir=log_dir)
            device = _FakeDevice(trace, [
                _send_chat_xml(), _send_chat_xml(input_text="合成读回歧义"),
                _send_chat_xml(outbound=(greeting,)),
            ])
            result = BossActions(device).send_text(
                ConversationRef(contact="张三", company="示例公司", job="后端工程师"),
                greeting, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
                before_send=rescue, on_input_verified=verified,
            )
        self.assertEqual(events, ["rescue", "verified"])
        self.assertEqual(result.status, "performed")
        self.assertEqual(result.new_outbound_messages, 1)
        self.assertEqual([call[1:3] for call in device.calls if call[0] == "tap"],
                         [(450, 2075), (990, 2075)])

    def test_send_text_preserves_draft_and_does_not_send_on_identity_mismatch(self) -> None:
        """已有草稿原样保留，身份不符时不准备输入法、不点击或发送。"""

        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-draft", log_dir=log_dir)
            device = _FakeDevice(trace, [_send_chat_xml(input_text="用户已有草稿")])
            with self.assertRaises(BossActionError) as raised:
                BossActions(device).send_text(
                    ref, "新招呼", keyboard_package="com.android.adbkeyboard", timeout_s=1.0,
                )
        self.assertEqual(raised.exception.reason, "draft_present")
        self.assertFalse(any(call[0] in {"tap", "input_text", "prepare_text_input"} for call in device.calls))

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-send-identity", log_dir=log_dir)
            device = _FakeDevice(trace, [_send_chat_xml(contact="另一位联系人")])
            with self.assertRaises(BossActionError) as raised:
                BossActions(device).send_text(
                    ref, "新招呼", keyboard_package="com.android.adbkeyboard", timeout_s=1.0,
                )
        self.assertEqual(raised.exception.reason, "identity_mismatch")
        self.assertFalse(any(call[0] in {"tap", "input_text", "prepare_text_input"} for call in device.calls))

    def test_send_text_verify_identity_false_sends_by_context_only(self) -> None:
        """未读回复不按列表身份拦截：联系人/公司/职位全不同仍发送成功。"""

        greeting = "您好，我关注这个岗位。"
        other_identity = {"contact": "李四", "company": "另一家公司", "job": "另一个职位"}
        chat_before = _send_chat_xml(**other_identity)
        chat_draft = _send_chat_xml(input_text=greeting, **other_identity)
        chat_after = _send_chat_xml(outbound=(greeting,), **other_identity)
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-send-context-only", log_dir=log_dir)
            device = _FakeDevice(trace, [chat_before, chat_draft, chat_after])
            result = messages.send_text(
                BossActions(device), ref, greeting,
                keyboard_package="com.android.adbkeyboard",
                deadline=time.monotonic() + 10.0,
                operation_id="offline-send-context-only",
                verify_identity=False,
            )

        self.assertEqual(result.status, "performed")
        self.assertEqual(result.new_outbound_messages, 1)
        self.assertEqual(result.input_method_restore, "restored")

    def test_send_text_treats_real_reply_placeholder_as_empty_input(self) -> None:
        """真机输入框占位不算草稿；仍拦截真实草稿。

        “回复消息”“和Ta聊一聊~”（含全角变体）按整段相等识别为空；包含该字样
        但另有内容的真实草稿保持原文并返回``draft_present``，不点击、不输入、
        不准备输入法。
        """

        greeting = "您好，我关注这个岗位。"
        real_field = {"input_resource_id": "com.hpbr.bosszhipin:id/editText_with_scrollbar"}
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")

        for placeholder in ("回复消息", "和Ta聊一聊~", "和Ta聊一聊～"):
            with self.subTest(placeholder=placeholder), tempfile.TemporaryDirectory() as log_dir:
                trace = TraceContext.create("b2-reply-placeholder", log_dir=log_dir)
                device = _FakeDevice(trace, [
                    _send_chat_xml(input_text=placeholder, **real_field),
                    _send_chat_xml(input_text=greeting, **real_field),
                    _send_chat_xml(outbound=(greeting,), **real_field),
                ])
                result = BossActions(device).send_text(
                    ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
                )
                taps = [call for call in device.calls if call[0] == "tap"]

            self.assertEqual(result.status, "performed")
            self.assertIsNone(result.reason)
            self.assertEqual(result.new_outbound_messages, 1)
            self.assertEqual(
                [call[1] for call in device.calls if call[0] == "input_text"], [greeting],
            )
            self.assertEqual(len(taps), 2)

        for draft in ("回复消息，您好", "和Ta聊一聊~ 我在补充一句", "用户已有草稿"):
            with self.subTest(draft=draft), tempfile.TemporaryDirectory() as log_dir:
                trace = TraceContext.create("b2-reply-placeholder-draft", log_dir=log_dir)
                device = _FakeDevice(trace, [_send_chat_xml(input_text=draft, **real_field)])
                with self.assertRaises(BossActionError) as raised:
                    BossActions(device).send_text(
                        ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=1.0,
                    )

            self.assertEqual(raised.exception.reason, "draft_present")
            self.assertFalse(any(
                call[0] in {"tap", "input_text", "prepare_text_input"} for call in device.calls
            ))

    def test_send_text_confirms_exact_tail_outbound_when_extra_rows_appear(self) -> None:
        """无稳定 ID 且同屏多出非出站行时，全文一致的尾部出站仍可确认为 performed。

        兜底只要求唯一新增出站整段等于本次文本、位于最新尾部、输入框已恢复为空
        且无失败/发送中状态；输入框未清空时不得据此判定成功。
        """

        greeting = "您好，我关注这个岗位。"
        before = _send_chat_xml(outbound=("旧消息",), message_ids=("old",))
        draft = _send_chat_xml(input_text=greeting, outbound=("旧消息",), message_ids=("old",))
        added_rows = (
            '<node resource-id="message_item" data-id="receipt" direction="inbound" type="text">'
            '<node text="对方回执"/></node>'
            f'<node resource-id="message_item" direction="outbound" type="text">'
            f'<node text="{html.escape(greeting, quote=True)}"/></node>'
        )
        header_without_messages = before.split('<node resource-id="message_item"', 1)[0]
        after_confirmed = f"{header_without_messages}{added_rows}</hierarchy>"
        after_draft_left = _send_chat_xml(
            input_text=greeting, outbound=("旧消息",), message_ids=("old",),
        ).replace("</hierarchy>", f"{added_rows}</hierarchy>")
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")

        cases = (("consumed", after_confirmed, "performed", 1), ("draft", after_draft_left, "unknown", 0))
        for name, after, expected_status, expected_count in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as log_dir:
                trace = TraceContext.create(f"b2-exact-tail-{name}", log_dir=log_dir)
                device = _FakeDevice(trace, [before, draft, after])
                result = BossActions(device).send_text(
                    ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
                )

            self.assertEqual(result.status, expected_status)
            self.assertEqual(result.new_outbound_messages, expected_count)
            self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

    def test_send_text_unknown_history_and_restore_failure_are_reported_separately(self) -> None:
        """历史同文不能证明本轮发送，恢复失败也不覆盖已核验发送结果。"""

        greeting = "你好"
        snapshots = [
            _send_chat_xml(outbound=(greeting,)),
            _send_chat_xml(input_text=greeting, outbound=(greeting,)),
            _send_chat_xml(outbound=(greeting,)),
        ]
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-send-unknown", log_dir=log_dir)
            device = _FakeDevice(trace, snapshots)
            result = BossActions(device).send_text(
                ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
            )
        self.assertEqual(result.status, "unknown")
        self.assertEqual(result.new_outbound_messages, 0)
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-restore-failed", log_dir=log_dir)
            device = _FakeDevice(trace, [
                _send_chat_xml(),
                _send_chat_xml(input_text=greeting),
                _send_chat_xml(outbound=(greeting,)),
            ])
            device.restore_error = DeviceError(operation="restore_text_input", reason="restore_failed")
            result = BossActions(device).send_text(
                ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
            )
        self.assertEqual(result.status, "performed")
        self.assertEqual(result.new_outbound_messages, 1)
        self.assertEqual(result.input_method_restore, "failed")

    def test_send_text_does_not_count_old_same_text_scrolled_before_baseline_tail(self) -> None:
        """键盘隐藏后滚入的旧同文即使方向正确，也因位于发送前尾锚点之前而未知。"""

        greeting = "旧招呼"
        anchor_before = _send_chat_xml(outbound=("发送前锚点",), message_ids=("anchor",))
        anchor_draft = _send_chat_xml(
            input_text=greeting, outbound=("发送前锚点",), message_ids=("anchor",),
        )
        older_same_text_after = _send_chat_xml(
            outbound=(greeting, "发送前锚点"), message_ids=("old-message", "anchor"),
        )
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-send-scrolled-history", log_dir=log_dir)
            device = _FakeDevice(trace, [anchor_before, anchor_draft, older_same_text_after])
            result = BossActions(device).send_text(
                ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=6.0,
            )

        self.assertEqual(result.status, "unknown")
        self.assertEqual(result.new_outbound_messages, 0)
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

    def test_send_text_does_not_reclassify_old_message_status_as_new(self) -> None:
        """同一稳定消息 ID 仅内容状态变化，不能成为本轮新增消息。"""

        greeting = "旧招呼"
        before = _send_chat_xml(outbound=(greeting,), message_ids=("old-id",)).replace(
            '<node text="旧招呼"/>', '<node text="旧招呼"/><node text="已读"/>',
        )
        draft = before.replace('text="" bounds=', 'text="旧招呼" bounds=')
        after = _send_chat_xml(outbound=(greeting,), message_ids=("old-id",))
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-old-state-change", log_dir=log_dir)
            device = _FakeDevice(trace, [before, draft, after])
            result = BossActions(device).send_text(
                ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=6.0,
            )
        self.assertEqual(result.status, "unknown")
        self.assertEqual(result.new_outbound_messages, 0)
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

    def test_send_text_does_not_dispatch_restore_after_absolute_deadline(self) -> None:
        """设备超期返回时，不再用最小正超时突破调用方总截止时间。"""

        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        clock = {"now": 100.0}
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-absolute-deadline", log_dir=log_dir)
            device = _FakeDevice(trace, [_send_chat_xml()])
            original_prepare = device.prepare_text_input

            def overdue_prepare(*args, **kwargs):
                """模拟已派发设备准备在总截止时间后才返回。"""

                session = original_prepare(*args, **kwargs)
                clock["now"] = 111.0
                return session

            device.prepare_text_input = overdue_prepare
            with patch("actions.boss.messages.time.monotonic", side_effect=lambda: clock["now"]):
                result = messages.send_text(
                    BossActions(device), ref, "您好", keyboard_package="com.android.adbkeyboard",
                    deadline=110.0, operation_id="offline-deadline",
                )
        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.input_method_restore, "not_attempted_deadline")
        self.assertNotIn("restore_text_input", [call[0] for call in device.calls])
        self.assertNotIn("tap", [call[0] for call in device.calls])

    def test_start_conversation_accepts_real_new_job_confirmation_phrase(self) -> None:
        """按真实新职位提示文案选择唯一“沟通新职位”控件并区分新沟通。"""

        dialog = (
            '<hierarchy><node resource-id="dialog" text="温馨提示：是否就新职位继续沟通？"/>'
            '<node resource-id="dialog_actions" clickable="true" bounds="[100,900][980,1400]">'
            '<node resource-id="confirm_new_job" clickable="true" text="沟通新职位" '
            'bounds="[450,1100][850,1300]"/></node></hierarchy>'
        )
        ref = JobRef(title="后端工程师", company="示例公司", recruiter="张三")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-new-job-confirm", log_dir=log_dir)
            device = _FakeDevice(trace, [
                _job_detail_xml(action="继续沟通"), dialog, _send_chat_xml(),
            ])
            result = BossActions(device).start_conversation(ref, timeout_s=10.0)

        self.assertEqual(result.mode, "new_job_contact")
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

    def test_send_text_rejects_failure_marker_and_insufficient_restore_budget(self) -> None:
        """发送失败状态不算已发送，且没有恢复预留时不准备或点击发送。"""

        greeting = "您好，我关注这个岗位。"
        failed = _send_chat_xml(outbound=(greeting, greeting)).replace(
            '<node text="您好，我关注这个岗位。"/>',
            '<node text="您好，我关注这个岗位。"/><node resource-id="message_status" text="发送失败"/>',
        )
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-send-failure", log_dir=log_dir)
            device = _FakeDevice(trace, [
                _send_chat_xml(), _send_chat_xml(input_text=greeting), failed,
            ])
            result = BossActions(device).send_text(
                ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
            )
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.reason, "send_failed")
        self.assertEqual(result.new_outbound_messages, 0)

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-send-reserve", log_dir=log_dir)
            device = _FakeDevice(trace, [_send_chat_xml()])
            result = BossActions(device).send_text(
                ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=3.0,
            )
        self.assertEqual(result.status, "not_performed")
        self.assertEqual(result.reason, "send_restore_budget_unavailable")
        self.assertNotIn("prepare_text_input", [call[0] for call in device.calls])

    def test_send_text_keeps_pending_delivery_unknown(self) -> None:
        """新增我方气泡仍标为发送中时到期返回 unknown，而非 performed。"""

        greeting = "您好，我关注这个岗位。"
        sending = _send_chat_xml(outbound=("旧消息", greeting)).replace(
            '<node text="您好，我关注这个岗位。"/>',
            '<node text="您好，我关注这个岗位。"/><node resource-id="message_status" text="发送中"/>',
        )
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b2-send-pending", log_dir=log_dir)
            device = _FakeDevice(trace, [
                _send_chat_xml(), _send_chat_xml(input_text=greeting), sending,
            ])
            result = BossActions(device).send_text(
                ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=6.0,
            )

        self.assertEqual(result.status, "unknown")
        self.assertEqual(result.reason, "send_pending_unconfirmed")
        self.assertEqual(result.new_outbound_messages, 0)

    def test_list_keeps_system_row_and_unknown_unread(self) -> None:
        """系统通知独立分类，缺少角标的行不因筛选模式变成已读或未读。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-list", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml(selected="未读")])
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
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-list-weekday", log_dir=log_dir)
            device = _FakeDevice(trace, [weekday_xml])
            weekday = messages.read_conversation_list(
                _actions(device), deadline=1e12, operation_id="op-2",
            )
        self.assertEqual(weekday.items[0].timestamp_text, "星期一")
        self.assertIn("visible_system_marker", result.items[1].kind_evidence)

        # 预览正文里的日期形状不能被当作会话时间；只读取已校准的 tv_time_v2。
        preview_date_xml = _messages_xml().replace(
            'text="你好，最近怎么样"', 'text="约你11月29日面试"', 1,
        )
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-list-preview-date", log_dir=log_dir)
            device = _FakeDevice(trace, [preview_date_xml])
            preview_date = messages.read_conversation_list(
                _actions(device), deadline=1e12, operation_id="op-3",
            )
        self.assertEqual(preview_date.items[0].timestamp_text, "10:20")
        self.assertEqual(preview_date.items[0].preview, "约你11月29日面试")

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

    def test_scroll_preserves_current_filter_source(self) -> None:
        """滚动读取沿用当前筛选来源，避免把已应用筛选降级为 existing_filter。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-scroll-filter-source", log_dir=log_dir)
            actions = _actions(_FakeDevice(trace, [
                _messages_xml(filter_active=True), _messages_xml(filter_active=True),
            ]))
            actions._conversation_filter_source = "read"
            result = actions.scroll_conversations("down", timeout_s=2.0)

        self.assertEqual(result.filter_source, "read")
        self.assertTrue(result.filter_active)
        self.assertEqual(result.items[0].filter_source, "read")

    def test_scroll_without_known_filter_source_keeps_existing_filter(self) -> None:
        """未注入筛选来源时沿用 existing_filter，不伪造已读来源。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-scroll-filter-existing", log_dir=log_dir)
            actions = _actions(_FakeDevice(trace, [
                _messages_xml(filter_active=True), _messages_xml(filter_active=True),
            ]))
            result = actions.scroll_conversations("down", timeout_s=2.0)

        self.assertEqual(result.filter_source, "existing_filter")
        self.assertTrue(result.filter_active)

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

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-scroll-batch", log_dir=log_dir)
            device = _FakeDevice(trace, snapshots)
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

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-scroll-batch-invalid", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml()])
            actions = _actions(device)
            for value in (0, 5, True, 1.5, "2", None):
                with self.subTest(swipe_count=value):
                    with self.assertRaises(ValueError):
                        actions.scroll_conversations("up", timeout_s=2.0, swipe_count=value)

        self.assertEqual([call for call in device.calls if call[0] == "swipe"], [])

    def test_duplicate_identity_is_ambiguous_without_collapsing_rows(self) -> None:
        """重复可见联系人保留两行并标记歧义，不能只按文本点击。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-duplicate", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml(duplicate=True)])
            result = messages.read_conversation_list(_actions(device), deadline=1e12, operation_id="op-2")

        self.assertEqual(len(result.items), 3)
        self.assertTrue(result.items[0].ref.identity_ambiguous)
        self.assertTrue(result.items[2].ref.identity_ambiguous)

    def test_filter_requires_selection_confirmation_and_applied_result(self) -> None:
        """筛选需验证选中项、确定按钮和结果页取消控件，不能把 selected 当已应用。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-filter", log_dir=log_dir)
            device = _FakeDevice(trace, [
                _messages_xml(), _filter_panel_xml(), _filter_panel_xml("未读"),
                _messages_xml(filter_active=True),
            ])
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
                    PageState(PageKind.MESSAGES, "com.hpbr.bosszhipin", ".MainActivity"),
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
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-filter-poll", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml()])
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

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-filter-missing", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml()])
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

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-filter-slow", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml()])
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
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-filter-budget", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml()])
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
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-filter-reopen", log_dir=log_dir)
            device = _FakeDevice(trace, [
                _messages_xml(),                      # 初始读取：列表
                _messages_xml(),                      # 第一次点击后：窗口内无面板
                _filter_panel_xml(),                  # 第二次点击后：面板出现并含目标选项
                _filter_panel_xml("未读"),            # 点击选项后
                _messages_xml(filter_active=True),    # 点击确定后
            ])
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
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-filter-diagnostics", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml()])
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
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-filter-retry-budget", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml()])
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

    def test_filter_restore_cancels_once_and_verifies_original_state(self) -> None:
        """原列表未筛选时只点一次唯一取消控件并核验恢复状态。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-filter-restore", log_dir=log_dir)
            device = _FakeDevice(trace, [
                _messages_xml(filter_active=True), _messages_xml(filter_active=False),
            ])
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
            with self.subTest(active=active, original=original), tempfile.TemporaryDirectory() as log_dir:
                trace = TraceContext.create("b3-restore-reuse", log_dir=log_dir)
                device = _FakeDevice(trace, [
                    _messages_xml(filter_active=active), _messages_xml(),
                ])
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
            with self.subTest(case=case), tempfile.TemporaryDirectory() as log_dir:
                trace = TraceContext.create("b3-restore-fallback", log_dir=log_dir)
                device = _FakeDevice(trace, [_messages_xml(filter_active=True), _messages_xml()])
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
            with self.subTest(xml=xml), tempfile.TemporaryDirectory() as log_dir:
                trace = TraceContext.create("b3-restore-xml", log_dir=log_dir)
                device = _FakeDevice(trace, [_messages_xml(filter_active=True), _messages_xml()])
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
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as log_dir:
                trace = TraceContext.create("b3-restore-contract", log_dir=log_dir)
                device = _FakeDevice(trace, [_messages_xml(filter_active=active)])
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

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-filter-preserve", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml(filter_active=True)])
            result = _actions(device).restore_conversation_filter(
                original_active=True, timeout_s=2.0,
            )

        self.assertTrue(result.filter_active)
        self.assertIn("original_filter_preserved", result.status_evidence)
        self.assertNotIn("tap", [call[0] for call in device.calls])

    def test_filter_failure_closes_panel_with_one_back(self) -> None:
        """面板已展开但目标选项缺失时，失败前按一次 BACK 关闭并确认回到未筛选列表。"""

        clock = _FakeClock()
        shell = _messages_with_panel_shell_xml(("全部", "未读"))
        state = {"panel": True}

        def dump(*_args, **_kwargs):
            """面板期间返回缺目标选项的面板，BACK 之后返回未筛选列表。"""

            return shell if state["panel"] else _messages_xml()

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-filter-close", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml()])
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

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-filter-confirmed", log_dir=log_dir)
            device = _FakeDevice(trace, [
                _messages_xml(), _filter_panel_xml("已读"), _messages_xml(),
            ])
            with self.assertRaises(BossActionError) as raised:
                _actions(device).set_conversation_filter("read", timeout_s=2.0)

        self.assertEqual(raised.exception.reason, "filter_application_unconfirmed")
        self.assertTrue(raised.exception.effect_may_have_occurred)
        self.assertNotIn("press_key", [call[0] for call in device.calls])

    def test_restore_recovers_cancel_control_after_panel_back(self) -> None:
        """恢复时 tv_filter 被面板遮挡，按一次 BACK 后重读并成功取消筛选。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-restore-covered", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml(filter_active=True)])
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

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-restore-covered-twice", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml(filter_active=True)])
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

    def test_empty_or_numeric_badge_text_without_red_image_stays_unknown(self) -> None:
        """空角标容器或任意数字文本都不能单独证明未读。"""

        xml = _messages_xml().replace(
            '<node class="android.widget.TextView" resource-id="unread_badge" text="2" '
            'bounds="[149,522][193,566]"/>',
            '<node resource-id="noise_label" text="7"/>',
            1,
        )
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-numeric-noise", log_dir=log_dir)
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
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-screenshot-failure", log_dir=log_dir)
            device = _FakeDevice(trace, [xml])
            device.screenshot_error = DeviceError(operation="screenshot", reason="read_failed")
            result = _actions(device).read_conversation_list(timeout_s=2.0)

        self.assertIsNone(result.items[0].unread)
        self.assertEqual(result.items[0].unread_evidence, "screenshot_read_failed")
        self.assertEqual(result.items[0].filter_source, "unfiltered")

    def test_screenshot_red_badge_can_confirm_only_its_xml_aligned_row(self) -> None:
        """配对截图红色像素仅确认边界一致的对应行，其他行保持 unknown。"""

        xml = _messages_xml().replace(
            '<node class="android.widget.TextView" resource-id="unread_badge" text="2" '
            'bounds="[149,522][193,566]"/>',
            '',
            1,
        )
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-red-badge", log_dir=log_dir)
            device = _FakeDevice(trace, [xml])
            device.screen_png = _badge_screen_png((149, 522, 193, 566))
            result = _actions(device).read_conversation_list(timeout_s=3.0)

        self.assertEqual(result.items[0].unread, True)
        self.assertEqual(result.items[0].unread_evidence, "screenshot_red_badge")
        self.assertIsNone(result.items[0].unread_count)
        self.assertIsNone(result.items[1].unread)

    def test_lazy_png_decode_skips_pixels_without_overlay(self) -> None:
        """无唯一 overlay 时不触发逐行 unfilter，仍稳定产出 badge_subcontrol_unavailable。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-lazy-skip", log_dir=log_dir)
            device = _FakeDevice(trace, [_real_structure_list_xml()])
            with patch.object(
                messages, "_unfilter_png", side_effect=AssertionError("pixels decoded"),
            ):
                result = _actions(device).read_conversation_list(timeout_s=2.0)

        self.assertIsNone(result.items[0].unread)
        self.assertEqual(result.items[0].unread_evidence, "badge_subcontrol_unavailable")

    def test_corrupt_png_still_reports_screenshot_invalid(self) -> None:
        """头/IDAT 解压失败仍在列表解析阶段收敛为 screenshot_invalid，不抛出。"""

        no_badge = _messages_xml().replace(
            '<node class="android.widget.TextView" resource-id="unread_badge" text="2" '
            'bounds="[149,522][193,566]"/>',
            '',
            1,
        )
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-corrupt-png", log_dir=log_dir)
            device = _FakeDevice(trace, [no_badge])
            device.screen_png = b"\x89PNG\r\n\x1a\nnot-a-real-png"
            result = _actions(device).read_conversation_list(timeout_s=2.0)

        self.assertIsNone(result.items[0].unread)
        self.assertEqual(result.items[0].unread_evidence, "screenshot_invalid")

    def test_invalid_png_filter_converges_without_raising(self) -> None:
        """逐行 unfilter 时才发现的非法过滤器收敛为 screenshot_invalid，不冒出解析。"""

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
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-bad-filter", log_dir=log_dir)
            device = _FakeDevice(trace, [no_badge])
            device.screen_png = bad_filter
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

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-replay-row-unknown", log_dir=log_dir)
            device = _FakeDevice(trace, [frame_xml(frame)])
            device.screen_png = (CORPUS_ROOT / frame["files"]["png"]).read_bytes()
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
            with self.subTest(receipt=receipt), tempfile.TemporaryDirectory() as log_dir:
                trace = TraceContext.create(f"b3-receipt-{index}", log_dir=log_dir)
                device = _FakeDevice(trace, [_real_structure_list_xml(receipt=receipt)])
                result = _actions(device).read_conversation_list(timeout_s=2.0)

                summary = result.items[0]
                self.assertIsNone(summary.unread)
                self.assertEqual(summary.unread_evidence, "badge_subcontrol_unavailable")

    def test_red_avatar_pixels_do_not_prove_read_or_unread(self) -> None:
        """头像本身是红色时既不能判我方已读也不能判未读；缺少角标子控件保持 unknown。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-red-avatar", log_dir=log_dir)
            device = _FakeDevice(trace, [_real_structure_list_xml()])
            # 整块头像填充纯红，模拟真机红色头像；无角标子控件时不得据此判定。
            device.screen_png = _badge_screen_png((55, 378, 193, 516))
            result = _actions(device).read_conversation_list(timeout_s=2.0)

        summary = result.items[0]
        self.assertIsNone(summary.unread)
        self.assertEqual(summary.unread_evidence, "badge_subcontrol_unavailable")

    def test_clipped_or_missing_screenshot_row_stays_unknown(self) -> None:
        """行越出视口或截图缺失时不因空 badge_view 判读，保持 unknown。"""

        clipped = _real_structure_list_xml(row_bounds="[0,2130][1080,2340]")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-clipped", log_dir=log_dir)
            clipped_result = _actions(_FakeDevice(trace, [clipped])).read_conversation_list(timeout_s=2.0)
        self.assertIsNone(clipped_result.items[0].unread)
        self.assertEqual(clipped_result.items[0].unread_evidence, "row_incomplete_or_clipped")

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-no-shot", log_dir=log_dir)
            device = _FakeDevice(trace, [_real_structure_list_xml()])
            device.screenshot_error = DeviceError(operation="screenshot", reason="read_failed")
            no_shot = _actions(device).read_conversation_list(timeout_s=2.0)
        self.assertIsNone(no_shot.items[0].unread)
        self.assertEqual(no_shot.items[0].unread_evidence, "screenshot_read_failed")

    def test_clickable_toolbar_is_not_a_conversation_row(self) -> None:
        """RecyclerView 外同名资源或可点击控件不会混入会话行。"""

        xml = _messages_xml().replace(
            '<node class="androidx.recyclerview.widget.RecyclerView"',
            '<node resource-id="toolbar" clickable="true" bounds="[0,232][1080,489]">'
            '<node resource-id="tv_name" text="工具栏"/></node>'
            '<node class="androidx.recyclerview.widget.RecyclerView"',
            1,
        )
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-outside-row", log_dir=log_dir)
            result = _actions(_FakeDevice(trace, [xml])).read_conversation_list(timeout_s=2.0)

        self.assertEqual(len(result.items), 2)
        self.assertNotEqual(result.items[0].ref.contact, "工具栏")

    def test_scroll_conversation_returns_overlap_evidence(self) -> None:
        """聊天滚动只返回视口，并保留可解释的重复消息证据。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-scroll", log_dir=log_dir)
            device = _FakeDevice(trace, [_chat_xml(older=True), _chat_xml()])
            result = messages.scroll_conversation(
                _actions(device), "down", deadline=1e12, operation_id="op-4"
            )

        self.assertEqual(result.read_scope, "current_viewport")
        self.assertFalse(result.latest_tail_visible is True)
        self.assertEqual(len(result.overlap_evidence), 1)
        self.assertEqual(len(result.overlap_evidence[0]), 64)
        swipe = next(call for call in device.calls if call[0] == "swipe")
        self.assertGreater(swipe[2], swipe[4])

    def test_read_conversation_reports_viewport_scope_without_full_history_claim(self) -> None:
        """直接读取聊天页时保留当前视口范围和消息顺序。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-read", log_dir=log_dir)
            device = _FakeDevice(trace, [_chat_xml()])
            result = messages.read_conversation(
                _actions(device), deadline=1e12, operation_id="op-8"
            )

        self.assertEqual(result.read_scope, "current_viewport")
        self.assertEqual([message.order for message in result.messages], [0, 1])
        self.assertIsNone(result.latest_tail_visible)

    def test_open_conversation_marks_possible_unread_consumption(self) -> None:
        """打开带未读角标的会话后明确记录角标可能消耗。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-open", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml(), _chat_xml()])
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
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-row-full", log_dir=log_dir)
            clipped = _actions(_FakeDevice(trace, [
                _borderless_row_list_xml(viewport_bounds="[0,900][1080,1050]"),
            ])).read_conversation_list(timeout_s=2.0)

        self.assertEqual(replayed.items[0].bounds, (0, 423, 1080, 633))
        self.assertIn("visible_bounds", replayed.items[0].row_evidence)
        self.assertNotIn("row_incomplete_or_clipped", replayed.items[0].row_evidence)
        self.assertEqual(clipped.items[0].bounds, (0, 955, 1080, 1066))
        self.assertEqual(clipped.items[0].unread_evidence, "row_incomplete_or_clipped")

    def test_open_ambiguous_reference_does_not_tap(self) -> None:
        """身份歧义在派发点击前失败。"""

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-ambiguous", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml(duplicate=True)])
            with self.assertRaises(BossActionError) as raised:
                messages.open_conversation(
                    _actions(device), "张三", deadline=1e12, operation_id="op-7"
                )

        self.assertEqual(raised.exception.reason, "target_ambiguous")
        self.assertNotIn("tap", [call[0] for call in device.calls])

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
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b1-b3-facade", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml()])
            actions = BossActions(device)
            called: list[tuple[str, str]] = []
            patches = []
            for module, name, _ in methods:
                def invoke(owner, *args, deadline, operation_id, expected_ref=None, before=None, swipe_count=1, include_screenshot=True, _name=name):
                    """记录薄 facade 传递的绑定对象、总截止时间和操作 ID。"""

                    self.assertIs(owner, actions)
                    self.assertIsNone(expected_ref)
                    self.assertIsNone(before)
                    self.assertTrue(include_screenshot)
                    if _name == "scroll_conversations":
                        self.assertEqual(swipe_count, 1)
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

    def test_message_body_does_not_infer_direction_or_media_type(self) -> None:
        """正文里的方向、系统和图片字样不覆盖结构证据，嵌套文本不复制消息。"""

        xml = (
            '<hierarchy><node text="聊天"/><node class="android.widget.EditText"/>'
            '<node text="发送"/><node resource-id="message_item">'
            '<node resource-id="message_text" class="android.widget.TextView" '
            'text="我方说 system 图片 latest bottom_visible 只是正文"/></node></hierarchy>'
        )
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-body-labels", log_dir=log_dir)
            view = BossActions(_FakeDevice(trace, [xml])).read_conversation(timeout_s=2.0)
            records = Path(trace.log_path).read_text(encoding="utf-8")

        self.assertEqual(len(view.messages), 1)
        self.assertEqual(view.messages[0].direction, messages.MessageDirection.UNKNOWN)
        self.assertEqual(view.messages[0].type, messages.MessageType.TEXT)
        self.assertEqual(len(view.context_ref or ""), 64)
        self.assertIsNone(view.latest_tail_visible)
        self.assertNotIn("我方说 system 图片 latest bottom_visible 只是正文", records)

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
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-unclassified-row", log_dir=log_dir)
            result = BossActions(_FakeDevice(trace, [xml])).read_conversation_list(timeout_s=2.0)

        self.assertEqual(len(result.items), 1)
        self.assertEqual(result.items[0].kind, messages.ConversationKind.UNKNOWN)
        self.assertEqual(result.items[0].ref.contact, "未知通知")

    def test_row_text_does_not_become_list_boundary_evidence(self) -> None:
        """会话预览里的“没有更多”不代表同时到达列表顶部或底部。"""

        xml = _messages_xml().replace('你好，最近怎么样', '没有更多')
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-row-boundary-text", log_dir=log_dir)
            result = BossActions(_FakeDevice(trace, [xml])).read_conversation_list(timeout_s=2.0)

        self.assertIsNone(result.top_evidence)
        self.assertIsNone(result.bottom_evidence)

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
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-real-header", log_dir=log_dir)
            device = _FakeDevice(trace, [listing_xml, chat_xml])
            actions = BossActions(device)
            ref = actions.read_conversation_list(timeout_s=2.0).items[0].ref
            view = actions.open_conversation(ref, timeout_s=2.0)

        self.assertEqual(view.read_scope, "current_viewport")

    def test_read_conversation_list_include_screenshot_flag(self) -> None:
        """include_screenshot=False 不读截图、列表仍解析、未读视觉证据降级。"""

        with tempfile.TemporaryDirectory() as log_dir:
            skip_trace = TraceContext.create("b3-skip-screenshot", log_dir=log_dir)
            skip_device = _FakeDevice(skip_trace, [_real_structure_list_xml()])
            skipped = _actions(skip_device).read_conversation_list(
                timeout_s=2.0,
                include_screenshot=False,
            )
            default_trace = TraceContext.create("b3-default-screenshot", log_dir=log_dir)
            default_device = _FakeDevice(default_trace, [_real_structure_list_xml()])
            paired = _actions(default_device).read_conversation_list(
                timeout_s=2.0,
            )

        self.assertNotIn("screenshot", [call[0] for call in skip_device.calls])
        self.assertIsNone(skipped.screenshot)
        self.assertEqual(len(skipped.items), 1)
        self.assertEqual(skipped.items[0].ref.contact, "合成联系人")
        self.assertIsNone(skipped.items[0].unread)
        self.assertEqual(skipped.items[0].unread_evidence, "screenshot_skipped")
        self.assertIn("screenshot", [call[0] for call in default_device.calls])
        self.assertIsNotNone(paired.screenshot)
        self.assertEqual(paired.items[0].unread_evidence, "badge_subcontrol_unavailable")

    def test_open_conversation_reuses_fresh_listing_without_reread(self) -> None:
        """传入新鲜 listing 时点击前不整页读取/截图，仅前台核对一次并点击一次。"""

        clock = _FakeClock()
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-open-reuse", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml(), _chat_xml()])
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
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-open-stale", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml(), _chat_xml()])
            actions = BossActions(device)
            with patch.object(messages.time, "monotonic", clock.monotonic), \
                    patch.object(messages.time, "sleep", clock.sleep):
                listing = messages.read_conversation_list(
                    actions, deadline=1e12, operation_id="op-read",
                )
                dumps_after_list = device.dump_count
                device.foreground_activity = ".OtherActivity"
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
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-open-retry-success", log_dir=log_dir)
            device = _FakeDevice(trace, [dumps[0]])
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

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-open-retry-fail", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml()])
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
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-open-retry-dialog", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml()])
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

    def test_list_page_carries_ui_xml_and_screenshot_evidence(self) -> None:
        """列表读取保留原始 XML 与成功配对的截图；截图失败或尺寸不符时不附带截图。"""

        xml = _messages_xml()
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-evidence", log_dir=log_dir)
            device = _FakeDevice(trace, [xml])
            result = messages.read_conversation_list(
                _actions(device), deadline=1e12, operation_id="op-1",
            )
        self.assertEqual(result.ui_xml, xml)
        self.assertEqual(result.screenshot, device.screen_png)

        # 截图读取失败：保留 XML，但不携带截图。
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-evidence-no-shot", log_dir=log_dir)
            failed = _FakeDevice(trace, [xml])
            failed.screenshot_error = DeviceError(operation="screenshot", reason="read_failed")
            no_shot = messages.read_conversation_list(
                _actions(failed), deadline=1e12, operation_id="op-2",
            )
        self.assertEqual(no_shot.ui_xml, xml)
        self.assertIsNone(no_shot.screenshot)

        # 截图与 XML 根尺寸不匹配：同样不携带截图，避免把错配画面当证据复用。
        mismatched_xml = xml.replace('[0,0][1080,2400]', '[0,0][1000,2000]', 1)
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-evidence-mismatch", log_dir=log_dir)
            mismatched = messages.read_conversation_list(
                _actions(_FakeDevice(trace, [mismatched_xml])),
                deadline=1e12, operation_id="op-3",
            )
        self.assertIsNone(mismatched.screenshot)

        # 滚动读取同样携带最终视口的 XML 与截图证据。
        changed = _messages_xml().replace('text="张三"', 'text="李四"', 1)
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-evidence-scroll", log_dir=log_dir)
            scroll_device = _FakeDevice(trace, [_messages_xml(), changed])
            scrolled = messages.scroll_conversations(
                _actions(scroll_device), "down", deadline=1e12, operation_id="op-4",
            )
        self.assertEqual(scrolled.ui_xml, changed)
        self.assertEqual(scrolled.screenshot, scroll_device.screen_png)

    def test_locate_message_finds_by_key_and_exact_content(self) -> None:
        """按消息显式 ID 或裁剪后完全相等的正文定位唯一消息，子串不命中，零点击。"""

        chat = _send_chat_xml(outbound=("第一条", "第二条"), message_ids=("m1", "m2"))
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-locate-found", log_dir=log_dir)
            device = _FakeDevice(trace, [chat])
            actions = BossActions(device)
            by_key = actions.locate_message(timeout_s=2.0, message_key="m1")
            by_content = actions.locate_message(timeout_s=2.0, content="第二条")
            substring = actions.locate_message(timeout_s=2.0, content="第一")

        self.assertEqual(by_key.status, "found")
        self.assertEqual(by_key.page.kind, PageKind.CHAT)
        self.assertEqual(by_key.message.message_id, "m1")
        self.assertEqual(by_key.message.content, "第一条")
        self.assertEqual(by_key.matched_count, 1)
        self.assertEqual(by_key.target_key, messages._short_key("m1"))
        self.assertEqual(by_content.status, "found")
        self.assertEqual(by_content.message.message_id, "m2")
        self.assertEqual(by_content.message.content, "第二条")
        self.assertEqual(by_content.target_key, messages._short_key("第二条"))
        self.assertEqual(substring.status, "not_found")
        self.assertIsNone(substring.message)
        self.assertFalse(any(
            call[0] in {"tap", "swipe", "input_text", "prepare_text_input", "press_key", "long_press"}
            for call in device.calls
        ))

    def test_locate_message_reports_ambiguous_and_not_found(self) -> None:
        """相同正文的多条命中不挑一条，返回 ambiguous 与命中数；缺失返回 not_found。"""

        chat = _send_chat_xml(outbound=("重复", "重复"), message_ids=("d1", "d2"))
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-locate-ambiguous", log_dir=log_dir)
            device = _FakeDevice(trace, [chat])
            actions = BossActions(device)
            ambiguous = actions.locate_message(timeout_s=2.0, content="重复")
            missing = actions.locate_message(timeout_s=2.0, message_key="missing")

        self.assertEqual(ambiguous.status, "ambiguous")
        self.assertIsNone(ambiguous.message)
        self.assertEqual(ambiguous.matched_count, 2)
        self.assertIsNone(ambiguous.target_key)
        self.assertEqual(missing.status, "not_found")
        self.assertIsNone(missing.message)
        self.assertEqual(missing.matched_count, 0)
        self.assertFalse(any(
            call[0] in {"tap", "swipe", "input_text", "prepare_text_input", "press_key", "long_press"}
            for call in device.calls
        ))

    def test_locate_message_enforces_chat_page_identity_and_page_only(self) -> None:
        """非聊天页与身份不符在点击前返回状态；空条件只证明页面/身份，零点击。"""

        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-locate-non-chat", log_dir=log_dir)
            device = _FakeDevice(trace, [_messages_xml()])
            non_chat = BossActions(device).locate_message(timeout_s=2.0, message_key="m1")
        self.assertEqual(non_chat.status, "unsupported_page")
        self.assertIsNone(non_chat.message)
        self.assertFalse(any(
            call[0] in {"tap", "swipe", "input_text", "prepare_text_input", "press_key", "long_press"}
            for call in device.calls
        ))

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-locate-identity", log_dir=log_dir)
            device = _FakeDevice(trace, [_send_chat_xml(contact="另一位联系人")])
            mismatch = BossActions(device).locate_message(
                timeout_s=2.0, ref=ref, message_key="m1",
            )
        self.assertEqual(mismatch.status, "identity_mismatch")
        self.assertIsNone(mismatch.message)
        self.assertFalse(any(
            call[0] in {"tap", "swipe", "input_text", "prepare_text_input", "press_key", "long_press"}
            for call in device.calls
        ))

        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-locate-page-only", log_dir=log_dir)
            device = _FakeDevice(trace, [_send_chat_xml()])
            page_only = BossActions(device).locate_message(timeout_s=2.0, ref=ref)
        self.assertEqual(page_only.status, "found")
        self.assertEqual(page_only.page.kind, PageKind.CHAT)
        self.assertIsNone(page_only.message)
        self.assertEqual(page_only.matched_count, 0)
        self.assertIsNone(page_only.target_key)

    _NON_READ_CALLS = {"tap", "long_press", "input_text", "prepare_text_input"}

    def test_locate_conversation_finds_current_row_without_scrolling(self) -> None:
        """当前列表页唯一命中直接返回 found，零滚动、零点击/长按/输入。"""

        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-locate-conv-found", log_dir=log_dir)
            device = _FakeDevice(trace, [_conversation_list_xml(("张三",))])
            result = BossActions(device).locate_conversation(ref, timeout_s=2.0)

        self.assertEqual(result.status, "found")
        self.assertEqual(result.page.kind, PageKind.MESSAGES)
        self.assertEqual(result.summary.ref.contact, "张三")
        self.assertEqual(result.matched_count, 1)
        self.assertEqual(result.scans, 0)
        self.assertFalse(result.budget_exhausted)
        self.assertFalse(any(call[0] in self._NON_READ_CALLS for call in device.calls))
        self.assertFalse(any(call[0] == "swipe" for call in device.calls))

    def test_locate_conversation_scrolls_up_one_page_to_find(self) -> None:
        """首屏未命中时向较新方向翻一页命中，只滚动一次。"""

        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        snapshots = [
            _conversation_list_xml(("李四",)),
            _conversation_list_xml(("张三",)),
        ]
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-locate-conv-up", log_dir=log_dir)
            device = _FakeDevice(trace, snapshots)
            result = BossActions(device).locate_conversation(ref, timeout_s=2.0)

        self.assertEqual(result.status, "found")
        self.assertEqual(result.summary.ref.contact, "张三")
        self.assertEqual(result.scans, 1)
        self.assertEqual(len([call for call in device.calls if call[0] == "swipe"]), 1)
        self.assertFalse(any(call[0] in self._NON_READ_CALLS for call in device.calls))

    def test_locate_conversation_scrolls_to_top_then_down_to_find(self) -> None:
        """向上到顶后转向较旧方向再翻一页命中，共滚动两次，方向先上后下。"""

        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        snapshots = [
            _conversation_list_xml(("李四",)),
            _conversation_list_xml(("王五",), top=True),
            _conversation_list_xml(("张三",)),
        ]
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-locate-conv-both", log_dir=log_dir)
            device = _FakeDevice(trace, snapshots)
            result = BossActions(device).locate_conversation(ref, timeout_s=2.0)

        self.assertEqual(result.status, "found")
        self.assertEqual(result.summary.ref.contact, "张三")
        self.assertEqual(result.scans, 2)
        swipes = [call for call in device.calls if call[0] == "swipe"]
        self.assertEqual(len(swipes), 2)
        # 内容向上（较早）时手指下滑：y1 < y2；先上后下两种手势都出现。
        self.assertLess(swipes[0][2], swipes[0][4])
        self.assertGreater(swipes[1][2], swipes[1][4])
        self.assertFalse(any(call[0] in self._NON_READ_CALLS for call in device.calls))

    def test_locate_conversation_reports_not_found_at_bottom(self) -> None:
        """到顶再到底仍未命中返回 not_found，且未越界翻页。"""

        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        snapshots = [
            _conversation_list_xml(("李四",)),
            _conversation_list_xml(("王五",), top=True),
            _conversation_list_xml(("赵六",), bottom=True),
        ]
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-locate-conv-none", log_dir=log_dir)
            device = _FakeDevice(trace, snapshots)
            result = BossActions(device).locate_conversation(ref, timeout_s=2.0)

        self.assertEqual(result.status, "not_found")
        self.assertIsNone(result.summary)
        self.assertEqual(result.matched_count, 0)
        self.assertEqual(result.scans, 2)
        self.assertFalse(result.budget_exhausted)
        self.assertFalse(any(call[0] in self._NON_READ_CALLS for call in device.calls))

    def test_locate_conversation_reports_ambiguous_without_picking_one(self) -> None:
        """同页两行同身份返回 ambiguous 与命中数，不挑一条、零滚动。"""

        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-locate-conv-ambiguous", log_dir=log_dir)
            device = _FakeDevice(trace, [_conversation_list_xml(("张三", "张三"))])
            result = BossActions(device).locate_conversation(ref, timeout_s=2.0)

        self.assertEqual(result.status, "ambiguous")
        self.assertIsNone(result.summary)
        self.assertEqual(result.matched_count, 2)
        self.assertEqual(result.scans, 0)
        self.assertFalse(any(call[0] in self._NON_READ_CALLS for call in device.calls))
        self.assertFalse(any(call[0] == "swipe" for call in device.calls))

    def test_locate_conversation_unsupported_page_does_not_scroll(self) -> None:
        """非消息页返回 unsupported_page，且不开始翻页、不点击。"""

        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-locate-conv-nonpage", log_dir=log_dir)
            device = _FakeDevice(trace, [_send_chat_xml()])
            result = BossActions(device).locate_conversation(ref, timeout_s=2.0)

        self.assertEqual(result.status, "unsupported_page")
        self.assertEqual(result.page.kind, PageKind.CHAT)
        self.assertIsNone(result.summary)
        self.assertEqual(result.scans, 0)
        self.assertFalse(any(call[0] in self._NON_READ_CALLS for call in device.calls))
        self.assertFalse(any(call[0] == "swipe" for call in device.calls))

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
        with tempfile.TemporaryDirectory() as log_dir:
            trace = TraceContext.create("b3-parse-direct", log_dir=log_dir)
            device = _FakeDevice(trace, [xml])
            direct = messages.read_conversation_list(
                _actions(device), deadline=1e12, operation_id="op-direct",
            )
        parsed = messages.parse_conversation_list(
            page, xml, screenshot=device.screen_png,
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
        self.assertEqual(parsed.screenshot, device.screen_png)

        with self.assertRaises(ValueError):
            messages.parse_conversation_list("not-a-page", xml)
        with self.assertRaises(ValueError):
            messages.parse_conversation_list(page, "   ")


if __name__ == "__main__":
    unittest.main()
