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
    JobRef,
    ListPage,
    PageKind,
    PageState,
    jobs,
    messages,
    shortcuts,
)
from actions.device.interface import DeviceError, DeviceKey, ForegroundApp
from actions.device.trace import TraceContext
from tests.support.fakes import SnapshotDevice
from tests.support.factories import ctx, device_context, page_state
from tests.support.xml import chat_page, detail_page, node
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


def _filtered_png(
    width: int, height: int, channels: int, rows: list[bytes], filters: list[int]
) -> bytes:
    """按指定行过滤器 0–4 编码合成 PNG 扫描线，用于独立核对解码正确性。"""

    encoded = bytearray()
    previous = bytes(width * channels)
    for row, filter_type in zip(rows, filters):
        encoded.append(filter_type)
        for index, value in enumerate(row):
            left = row[index - channels] if index >= channels else 0
            up = previous[index]
            upper_left = previous[index - channels] if index >= channels else 0
            if filter_type == 0:
                predicted = 0
            elif filter_type == 1:
                predicted = left
            elif filter_type == 2:
                predicted = up
            elif filter_type == 3:
                predicted = (left + up) // 2
            elif filter_type == 4:
                base = left + up - upper_left
                pa, pb, pc = abs(base - left), abs(base - up), abs(base - upper_left)
                predicted = left if pa <= pb and pa <= pc else up if pb <= pc else upper_left
            else:
                raise ValueError("filter")
            encoded.append((value - predicted) & 255)
        previous = row
    color_type = 6 if channels == 4 else 2
    header = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", header) + _png_chunk(
        b"IDAT", zlib.compress(bytes(encoded))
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
        '<node resource-id="tv_name" text="通知"/>'
        '<node resource-id="tv_title" text="发布了新职位"/>'
        '<node resource-id="tv_msg" text="发布了新职位"/>'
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


def _unread_filter_mixed_list_xml(
    *,
    preview: str = (
        "Fullstack 架构师\n1，合成预览：是否熟悉以下技术\n"
        "a. System design, architecture?\nb. Full stack expertise..."
    ),
    hr_extra_attrs: str = "",
) -> str:
    """构造未读筛选下“系统卡片 + 红点计数 HR 行”的合成列表，布局对齐真机字段。"""

    escaped = html.escape(preview, quote=True).replace("\n", "&#10;")
    system = (
        '<node class="android.view.ViewGroup" resource-id="conversation_row" clickable="true" '
        'bounds="[0,489][1080,689]" conversation-id="system-card">'
        '<node resource-id="badge_view" class="android.widget.FrameLayout" bounds="[55,522][193,660]"/>'
        '<node resource-id="tv_name" text="合成公司 发布了新职位" bounds="[228,534][800,593]"/>'
        '<node resource-id="tv_msg" text="49位Boss新发布" bounds="[345,600][888,652]"/>'
        '<node resource-id="tv_time_v2" text="10:20" bounds="[888,500][1025,550]"/>'
        '</node>'
    )
    hr = (
        '<node class="android.view.ViewGroup" resource-id="conversation_row" clickable="true" '
        f'bounds="[0,689][1080,919]" conversation-id="hr-badge"{hr_extra_attrs}>'
        '<node resource-id="badge_view" class="android.widget.FrameLayout" bounds="[55,700][193,838]">'
        '<node class="android.widget.TextView" text="1" bounds="[149,700][193,744]"/>'
        '</node>'
        '<node resource-id="iv_avatar" class="android.widget.ImageView" bounds="[55,700][187,838]"/>'
        '<node resource-id="tv_name" text="合成联系人" bounds="[228,700][371,759]"/>'
        '<node resource-id="tv_position" text="合成环球服务中心 | Java" bounds="[371,705][651,754]"/>'
        '<node resource-id="tv_time" text="30-40K" bounds="[800,705][1025,754]"/>'
        f'<node resource-id="tv_msg" text="{escaped}" bounds="[228,770][888,880]"/>'
        '<node resource-id="tv_time_v2" text="星期三" bounds="[888,800][1025,850]"/>'
        '</node>'
    )
    return (
        '<hierarchy bounds="[0,0][1080,2400]">'
        '<node resource-id="tab_container"><node resource-id="tab_全部" text="全部"/></node>'
        '<node resource-id="tv_filter" text="取消筛选" clickable="true" bounds="[859,383][1025,457]"/>'
        '<node class="androidx.recyclerview.widget.RecyclerView" resource-id="recyclerView" '
        'scrollable="true" bounds="[0,489][1080,2218]">' + system + hr + '</node></hierarchy>'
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
        '<hierarchy><node text="聊天"/>' + header +
        '<node resource-id="chat_input" class="android.widget.EditText"/>'
        '<node text="发送"/>' + body + "</hierarchy>"
    )


def _send_chat_xml(
    *, input_text: str = "", outbound: tuple[str, ...] = (), contact: str = "张三",
    message_ids: tuple[str, ...] | None = None,
    company: str = "示例公司", job: str = "后端工程师", include_contact: bool = True,
    input_resource_id: str = "chat_input",
) -> str:
    """构造可核验身份、单一输入框和发送控件；支持真实占位提示资源 ID。"""
    ids = message_ids or tuple(f"message-{index}" for index in range(len(outbound)))
    body = "".join(
        f'<node resource-id="message_item" data-id="{html.escape(ids[index], quote=True)}" '
        f'direction="outbound" type="text"><node text="{html.escape(text, quote=True).replace(chr(10), "&#10;")}"/>'
        f'</node>'
        for index, text in enumerate(outbound)
    )
    header = node(resource_id="chat_header_contact", conversation_id="c-1",
                  text=contact) if include_contact else ""
    xml = chat_page(
        node(text="聊天") + header + node(resource_id="chat_header_company", text=company)
        + node(resource_id="chat_position", text=job), messages=body,
        input_attributes=dict(resource_id=input_resource_id, class_="android.widget.EditText",
                              text=input_text, bounds="[0,2000][900,2150]"),
        send_attributes=dict(resource_id="btn_send", clickable="true", text="发送",
                             bounds="[900,2000][1080,2150]"),
    )
    if "\n" in input_text:
        xml = xml.replace(f'text="{input_text}"',
                          f'text="{input_text.replace(chr(10), "&#10;")}"', 1)
    return xml


def _job_detail_xml(
    *, action: str = "立即沟通", title: str = "后端工程师",
    company: str = "示例公司", recruiter: str = "张三",
    boss_title: str | None = None, include_company: bool = True, include_recruiter: bool = True,
) -> str:
    """构造身份完整并带唯一沟通按钮的职位详情。"""
    fields = node(resource_id="tv_job_name", text=title)
    if include_company:
        fields += node(resource_id="tv_com_name", text=company)
    if boss_title is not None:
        fields += node(resource_id="tv_boss_title", text=boss_title)
    if include_recruiter:
        fields += node(resource_id="tv_boss_name", text=recruiter)
    fields += node(resource_id="btn_chat", clickable="true", text=action, bounds="[400,1900][700,2050]")
    return detail_page(fields, before=node(text="职位描述"),
                       viewport_attributes=dict(resource_id="rv_list", bounds="[0,100][1080,2200]"))


def _continue_job_dialog_xml(*, duplicate_confirm: bool = False) -> str:
    """构造真实结构的“已沟通过/新职位继续沟通”专有确认框。"""

    confirm = (
        '<node text="沟通新职位" class="android.widget.TextView" clickable="true" '
        'bounds="[562,1298][940,1419]"/>'
    )
    if duplicate_confirm:
        confirm += (
            '<node text="沟通新职位" class="android.widget.TextView" clickable="true" '
            'bounds="[562,1440][940,1560]"/>'
        )
    return (
        '<hierarchy rotation="0" package="com.hpbr.bosszhipin">'
        '<node index="0" class="android.widget.FrameLayout" bounds="[0,0][1080,2400]">'
        '<node index="0" class="android.widget.FrameLayout" bounds="[96,0][984,2356]">'
        '<node index="0" class="android.widget.LinearLayout" bounds="[96,893][984,1463]">'
        '<node index="0" resource-id="com.hpbr.bosszhipin:id/cl_container" '
        'class="android.view.ViewGroup" bounds="[96,893][984,1232]">'
        '<node index="0" text="温馨提示" resource-id="com.hpbr.bosszhipin:id/tv_title" '
        'class="android.widget.TextView" bounds="[151,948][929,1016]"/>'
        '<node index="1" text="您与该Boss已沟通过，是否就新职位示例岗位（示例城市）继续沟通？" '
        'resource-id="com.hpbr.bosszhipin:id/tv_content" class="android.widget.TextView" '
        'bounds="[151,1038][929,1150]"/>'
        '</node>'
        '<node index="1" resource-id="com.hpbr.bosszhipin:id/btn_container_view" '
        'class="android.widget.FrameLayout" bounds="[96,1298][984,1463]">'
        '<node index="0" resource-id="com.hpbr.bosszhipin:id/ll_buttons" '
        'class="android.widget.LinearLayout" bounds="[96,1298][984,1463]">'
        '<node index="0" text="取消" class="android.widget.TextView" clickable="true" '
        'bounds="[140,1298][518,1419]"/>'
        f'{confirm}'
        '</node></node></node></node></node></hierarchy>'
    )


class _FakeDevice(SnapshotDevice):
    """保留 B2/B3 调用格式、输入法替身和不自动 BACK 的页面语义。"""

    def __init__(self, trace: TraceContext, snapshots: list[str]) -> None:
        """绑定 B3 合成截图，滚动时推进到下一视口。"""
        super().__init__(trace, snapshots, device_alias="b3-test", screenshot=_blank_screen_png())
        self.advance_on_swipe = True
        self.restore_error = None
        self.input_replace_flags: list[bool] = []

    def _record(self, name, *args, timeout_s, parent_operation_id):
        """保持 B3 无屏幕尺寸记录、滚动参数不含时长的既有合同。"""
        if name != "screen_size":
            if name == "swipe":
                args = args[:4]
            super()._record(name, *args, timeout_s=timeout_s, parent_operation_id=parent_operation_id)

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
        self.input_replace_flags.append(replace_existing)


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
        with device_context(_FakeDevice, [_job_detail_xml(action="继续沟通"), chat], name='b2-existing-conversation') as (trace, device):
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
        with device_context(_FakeDevice, [_job_detail_xml(action="继续沟通"), dialog, _send_chat_xml()], name='b2-confirm') as (trace, device):
            result = BossActions(device).start_conversation(ref, timeout_s=2.0)

        self.assertEqual(result.mode, "existing_conversation")
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

        with device_context(_FakeDevice, [_job_detail_xml(), _send_chat_xml(contact="另一位联系人")], name='b2-contact-display') as (trace, device):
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
        with device_context(_FakeDevice, [detail, chat], name='b2-agency-identity') as (trace, device):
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
        with device_context(_FakeDevice, [detail, chat], name='b2-contact-unavailable') as (trace, device):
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
        with device_context(_FakeDevice, [detail, chat], name='b2-contact-display') as (trace, device):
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
        with device_context(_FakeDevice, [chat_before, chat_draft, chat_after], name='b2-send-delta') as (trace, device):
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
        self.assertEqual(result.ui_xml, chat_after)
        self.assertNotIn(chat_after, repr(result))
        self.assertEqual(
            [call[1] for call in device.calls if call[0] == "input_text"], [greeting],
        )
        taps = [call for call in device.calls if call[0] == "tap"]
        self.assertEqual(len(taps), 2)
        self.assertEqual(taps[-1][1:3], (990, 2075))

    def test_send_text_verifies_multiline_outbound_as_one_exact_message(self) -> None:
        """整段匹配单条新增气泡，支持普通多行与空行且排除旧同文。"""

        cases = (
            ("single", "完整正文", "performed"),
            ("multiple", "第一行\n第二行", "performed"),
            ("blank_line", "第一段\n\n第二段", "performed"),
        )
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        for name, text, expected in cases:
            old = _send_chat_xml(outbound=(text,), message_ids=("old-same",))
            draft = _send_chat_xml(input_text=text, outbound=(text,), message_ids=("old-same",))
            after = _send_chat_xml(outbound=(text, text), message_ids=("old-same", "new-same"))
            with self.subTest(case=name), device_context(
                _FakeDevice, [old, draft, after], name=f"b2-multiline-{name}",
            ) as (_trace, device):
                result = BossActions(device).send_text(
                    ref, text, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
                )
            self.assertEqual(result.status, expected, f"{name}: {result.reason}")
            self.assertEqual(result.new_outbound_messages, 1)
            self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

    def test_send_text_before_send_review_blocks_send_click(self) -> None:
        """输入读回不一致且视觉兜底拒绝时不点击发送，并返回明确原因。"""

        greeting = "您好，我关注这个岗位。"
        chat_before = _send_chat_xml()
        chat_draft = _send_chat_xml(input_text="合成读回歧义")
        with device_context(_FakeDevice, [chat_before, chat_draft, chat_draft], name='b2-send-review') as (trace, device):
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

    def test_send_text_always_runs_pre_click_check_after_input_review(self) -> None:
        """精确输入与视觉救援路径均先完成输入审核，再无条件执行发送前核对。"""

        text = "合成回复"
        for name, input_text, before_send in (
            ("exact", text, None),
            ("rescued", "读回歧义", True),
        ):
            events = []

            def freshness() -> bool:
                """记录最后 freshness 核对。"""

                events.append("freshness")
                return False

            def visual_review() -> bool:
                """记录歧义输入的视觉救援。"""

                events.append("visual")
                return True

            snapshots = [_send_chat_xml(), _send_chat_xml(input_text=input_text)]
            with self.subTest(case=name), device_context(
                _FakeDevice, snapshots, name=f"b2-pre-click-{name}",
            ) as (_trace, device):
                result = BossActions(device).send_text(
                    ConversationRef(contact="张三", company="示例公司", job="后端工程师"),
                    text, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
                    before_send=visual_review if before_send else None,
                    on_input_verified=freshness,
                )
            self.assertEqual(events, ["visual", "freshness"] if name == "rescued" else ["freshness"])
            self.assertEqual(result.status, "not_performed")
            self.assertEqual(result.reason, "input_review_rejected")
            self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 1)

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

        with device_context(_FakeDevice, [
                _send_chat_xml(), _send_chat_xml(input_text="合成读回歧义"),
                _send_chat_xml(outbound=(greeting,)),
            ], name='b2-input-rescue') as (trace, device):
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
        """已有草稿或身份不符时不准备输入法、不点击、不输入。"""
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        cases = (
            ("draft", _send_chat_xml(input_text="用户已有草稿"), "draft_present"),
            ("identity", _send_chat_xml(contact="另一位联系人"), "identity_mismatch"),
        )
        for case, xml, reason in cases:
            with self.subTest(case=case), device_context(_FakeDevice, [xml], name="b2-" + case) as (trace, device):
                with self.assertRaises(BossActionError) as raised:
                    BossActions(device).send_text(
                        ref, "新招呼", keyboard_package="com.android.adbkeyboard", timeout_s=1.0,
                    )
                self.assertEqual(raised.exception.reason, reason)
                self.assertFalse(any(
                    call[0] in {"tap", "input_text", "prepare_text_input"} for call in device.calls
                ))

    def test_send_text_replaces_only_verified_failed_auto_draft(self) -> None:
        """只替换调用方已核实哈希的旧自动草稿；未知草稿仍保持 draft_present。"""

        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        old_draft = "旧自动招呼，先前未发送"
        new_text = "新自动回复内容"
        allowed = (sha256(old_draft.strip().encode("utf-8")).hexdigest(),)
        old_chat = _send_chat_xml(input_text=old_draft)
        new_chat = _send_chat_xml(input_text=new_text)
        sent_chat = _send_chat_xml(outbound=(new_text,))
        with device_context(
            _FakeDevice, [old_chat, new_chat, sent_chat],
            name="b2-replace-known-draft",
        ) as (trace, device):
            result = BossActions(device).send_text(
                ref, new_text, keyboard_package="com.android.adbkeyboard",
                timeout_s=10.0, replace_verified_draft_sha256=allowed,
            )
        self.assertEqual(result.status, "performed")
        self.assertEqual(result.new_outbound_messages, 1)
        inputs = [call for call in device.calls if call[0] == "input_text"]
        self.assertEqual([call[1] for call in inputs], [new_text])
        self.assertEqual(device.input_replace_flags, [True])
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

        with device_context(_FakeDevice, [old_chat], name="b2-replace-unknown-draft") as (trace, device):
            with self.assertRaises(BossActionError) as raised:
                BossActions(device).send_text(
                    ref, new_text, keyboard_package="com.android.adbkeyboard",
                    timeout_s=10.0,
                    replace_verified_draft_sha256=(sha256("别的草稿".encode("utf-8")).hexdigest(),),
                )
        self.assertEqual(raised.exception.reason, "draft_present")
        self.assertFalse(any(
            call[0] in {"tap", "input_text", "prepare_text_input"} for call in device.calls
        ))

    def test_send_text_requires_confirmed_draft_hash_until_input(self) -> None:
        """用户确认的草稿哈希在发送前两次读屏都须仍精确存在，否则零输入零点击。"""

        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        old_draft = "合成用户确认清空的旧草稿"
        other_draft = "合成期间改成的陌生草稿"
        new_text = "合成替换后的回复"
        old_hash = sha256(old_draft.encode("utf-8")).hexdigest()
        old_chat = _send_chat_xml(input_text=old_draft)
        new_chat = _send_chat_xml(input_text=new_text)
        sent_chat = _send_chat_xml(outbound=(new_text,))

        with device_context(
            _FakeDevice, [old_chat, new_chat, sent_chat],
            name="b2-required-draft-replace",
        ) as (trace, device):
            result = BossActions(device).send_text(
                ref, new_text, keyboard_package="com.android.adbkeyboard",
                timeout_s=10.0,
                replace_verified_draft_sha256=(old_hash,),
                required_replace_draft_sha256=old_hash,
            )
        self.assertEqual(result.status, "performed")
        inputs = [call for call in device.calls if call[0] == "input_text"]
        self.assertEqual([call[1] for call in inputs], [new_text])
        self.assertEqual(device.input_replace_flags, [True])
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

        cases = (
            ("changed_before_read", [_send_chat_xml(input_text=other_draft)]),
            ("missing_before_read", [_send_chat_xml()]),
        )
        for name, snapshots in cases:
            with self.subTest(case=name), device_context(
                _FakeDevice, snapshots, name="b2-required-draft-" + name,
            ) as (trace, device):
                with self.assertRaises(BossActionError) as raised:
                    BossActions(device).send_text(
                        ref, new_text, keyboard_package="com.android.adbkeyboard",
                        timeout_s=10.0,
                        replace_verified_draft_sha256=(old_hash,),
                        required_replace_draft_sha256=old_hash,
                    )
                self.assertEqual(raised.exception.reason, "draft_present")
                self.assertFalse(any(
                    call[0] in {"tap", "input_text", "prepare_text_input"}
                    for call in device.calls
                ))

        refresh_cases = (
            ("changed_before_input", [old_chat, _send_chat_xml(input_text=other_draft)]),
            ("missing_before_input", [old_chat, _send_chat_xml()]),
        )
        for name, dump_snapshots in refresh_cases:
            with self.subTest(case=name), device_context(
                _FakeDevice, [old_chat], name="b2-required-refresh-" + name,
            ) as (trace, device):
                device.dump_snapshots = dump_snapshots
                result = BossActions(device).send_text(
                    ref, new_text, keyboard_package="com.android.adbkeyboard",
                    timeout_s=10.0,
                    replace_verified_draft_sha256=(old_hash,),
                    required_replace_draft_sha256=old_hash,
                )
                self.assertEqual((result.status, result.reason), ("not_performed", "draft_present"))
                self.assertFalse(any(
                    call[0] in {"tap", "input_text"} for call in device.calls
                ))

    def test_chat_input_draft_sha256_ignores_empty_and_invalid_xml(self) -> None:
        """残留草稿识别只返回唯一非空输入框哈希，不返回空输入或损坏 XML 的哈希。"""

        self.assertEqual(
            messages.chat_input_draft_sha256(_send_chat_xml(input_text="合成草稿")),
            sha256("合成草稿".encode("utf-8")).hexdigest(),
        )
        self.assertIsNone(messages.chat_input_draft_sha256(_send_chat_xml()))
        self.assertIsNone(messages.chat_input_draft_sha256("<hierarchy/>"))
        self.assertIsNone(messages.chat_input_draft_sha256("<"))
        self.assertIsNone(messages.chat_input_draft_sha256(None))

    def test_send_text_verify_identity_false_sends_by_context_only(self) -> None:
        """未读回复不按列表身份拦截：联系人/公司/职位全不同仍发送成功。"""

        greeting = "您好，我关注这个岗位。"
        other_identity = {"contact": "李四", "company": "另一家公司", "job": "另一个职位"}
        chat_before = _send_chat_xml(**other_identity)
        chat_draft = _send_chat_xml(input_text=greeting, **other_identity)
        chat_after = _send_chat_xml(outbound=(greeting,), **other_identity)
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        with device_context(_FakeDevice, [chat_before, chat_draft, chat_after], name='b2-send-context-only') as (trace, device):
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
            with self.subTest(placeholder=placeholder), device_context(_FakeDevice, [
                    _send_chat_xml(input_text=placeholder, **real_field),
                    _send_chat_xml(input_text=greeting, **real_field),
                    _send_chat_xml(outbound=(greeting,), **real_field),
                ], name='b2-reply-placeholder') as (trace, device):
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
            with self.subTest(draft=draft), device_context(_FakeDevice, [_send_chat_xml(input_text=draft, **real_field)], name='b2-reply-placeholder-draft') as (trace, device):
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

        before = _send_chat_xml(outbound=("旧消息",), message_ids=("old",))
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        for label, greeting in (
            ("single", "您好，我关注这个岗位。"),
            ("multiline", "第一行\n第二行\n\n第三行"),
        ):
            draft = _send_chat_xml(input_text=greeting, outbound=("旧消息",), message_ids=("old",))
            encoded = html.escape(greeting, quote=True).replace("\n", "&#10;")
            added_rows = (
                '<node resource-id="message_item" data-id="receipt" direction="inbound" type="text">'
                '<node text="对方回执"/></node>'
                f'<node resource-id="message_item" direction="outbound" type="text">'
                f'<node text="{encoded}"/></node>'
            )
            header_without_messages = before.split('<node resource-id="message_item"', 1)[0]
            after_confirmed = f"{header_without_messages}{added_rows}</hierarchy>"
            after_draft_left = _send_chat_xml(
                input_text=greeting, outbound=("旧消息",), message_ids=("old",),
            ).replace("</hierarchy>", f"{added_rows}</hierarchy>")
            cases = (
                ("consumed", after_confirmed, "performed", 1),
                ("draft", after_draft_left, "unknown", 0),
            )
            for name, after, expected_status, expected_count in cases:
                with self.subTest(text=label, case=name), device_context(
                    _FakeDevice, [before, draft, after], name=f"b2-exact-tail-{label}-{name}",
                ) as (_trace, device):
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
        with device_context(_FakeDevice, snapshots, name='b2-send-unknown') as (trace, device):
            result = BossActions(device).send_text(
                ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
            )
        self.assertEqual(result.status, "unknown")
        self.assertEqual(result.new_outbound_messages, 0)
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

        with device_context(_FakeDevice, [
                _send_chat_xml(),
                _send_chat_xml(input_text=greeting),
                _send_chat_xml(outbound=(greeting,)),
            ], name='b2-restore-failed') as (trace, device):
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
        with device_context(_FakeDevice, [anchor_before, anchor_draft, older_same_text_after], name='b2-send-scrolled-history') as (trace, device):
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
        with device_context(_FakeDevice, [before, draft, after], name='b2-old-state-change') as (trace, device):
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
        with device_context(_FakeDevice, [_send_chat_xml()], name='b2-absolute-deadline') as (trace, device):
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

        ref = JobRef(title="后端工程师", company="示例公司", recruiter="张三")
        with device_context(_FakeDevice, [
                _job_detail_xml(action="继续沟通"), _continue_job_dialog_xml(),
                _send_chat_xml(),
            ], name='b2-new-job-confirm') as (trace, device):
            result = BossActions(device).start_conversation(ref, timeout_s=10.0)

        self.assertEqual(result.mode, "new_job_contact")
        self.assertEqual(len([call for call in device.calls if call[0] == "tap"]), 2)

    def test_start_conversation_confirms_late_continue_job_dialog(self) -> None:
        """点击继续沟通后异步出现的确认框仍被唯一确认，不把聊天页误当可输入。"""

        ref = JobRef(title="后端工程师", company="示例公司", recruiter="张三")
        with device_context(_FakeDevice, [
                _job_detail_xml(action="继续沟通"), _send_chat_xml(),
            ], name='b2-late-new-job-confirm') as (trace, device):
            device.dump_snapshots = [
                _job_detail_xml(action="继续沟通"),
                _send_chat_xml(),
                _continue_job_dialog_xml(),
                _send_chat_xml(),
            ]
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
        with device_context(_FakeDevice, [
                _send_chat_xml(), _send_chat_xml(input_text=greeting), failed,
            ], name='b2-send-failure') as (trace, device):
            result = BossActions(device).send_text(
                ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=10.0,
            )
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.reason, "send_failed")
        self.assertEqual(result.new_outbound_messages, 0)

        with device_context(_FakeDevice, [_send_chat_xml()], name='b2-send-reserve') as (trace, device):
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
        with device_context(_FakeDevice, [
                _send_chat_xml(), _send_chat_xml(input_text=greeting), sending,
            ], name='b2-send-pending') as (trace, device):
            result = BossActions(device).send_text(
                ref, greeting, keyboard_package="com.android.adbkeyboard", timeout_s=6.0,
            )

        self.assertEqual(result.status, "unknown")
        self.assertEqual(result.reason, "send_pending_unconfirmed")
        self.assertEqual(result.new_outbound_messages, 0)

    def test_send_text_observation_timeout_returns_unknown_with_single_send_click(self) -> None:
        """点击后始终无新增出站时按保留预算到期返回 unknown，只点一次发送并可恢复输入法。"""

        greeting = "合成回复"
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        clock = {"now": 100.0}

        def fake_sleep(seconds: float) -> None:
            """推进合成单调时钟，避免测试真实等待。"""

            clock["now"] += seconds

        with device_context(_FakeDevice, [
                _send_chat_xml(), _send_chat_xml(input_text=greeting),
                _send_chat_xml(input_text=greeting),
            ], name='b2-send-observation-timeout') as (_trace, device):
            with patch("actions.boss.messages.time.monotonic", side_effect=lambda: clock["now"]), \
                    patch("actions.boss.messages.time.sleep", side_effect=fake_sleep):
                result = messages.send_text(
                    BossActions(device), ref, greeting,
                    keyboard_package="com.android.adbkeyboard",
                    deadline=106.0, operation_id="offline-observation-timeout",
                )

        self.assertEqual(result.status, "unknown")
        self.assertIn(result.reason, {"new_outbound_message_unconfirmed", "timeout"})
        self.assertEqual(result.new_outbound_messages, 0)
        self.assertEqual(result.input_method_restore, "restored")
        self.assertEqual(len([call for call in device.calls if call[0] == "input_text"]), 1)
        taps = [call for call in device.calls if call[0] == "tap"]
        self.assertEqual(len(taps), 2)
        self.assertEqual(taps[-1][1:3], (990, 2075))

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

    def test_duplicate_identity_is_ambiguous_without_collapsing_rows(self) -> None:
        """重复可见联系人保留两行并标记歧义，不能只按文本点击。"""

        with device_context(_FakeDevice, [_messages_xml(duplicate=True)], name='b3-duplicate') as (trace, device):
            result = messages.read_conversation_list(_actions(device), deadline=1e12, operation_id="op-2")

        self.assertEqual(len(result.items), 3)
        self.assertTrue(result.items[0].ref.identity_ambiguous)
        self.assertTrue(result.items[2].ref.identity_ambiguous)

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

    def test_scroll_conversation_returns_overlap_evidence(self) -> None:
        """聊天滚动只返回视口，并保留可解释的重复消息证据。"""

        with device_context(_FakeDevice, [_chat_xml(older=True), _chat_xml()], name='b3-scroll') as (trace, device):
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

        with device_context(_FakeDevice, [_chat_xml()], name='b3-read') as (trace, device):
            result = messages.read_conversation(
                _actions(device), deadline=1e12, operation_id="op-8"
            )

        self.assertEqual(result.read_scope, "current_viewport")
        self.assertEqual([message.order for message in result.messages], [0, 1])
        self.assertIsNone(result.latest_tail_visible)

    def test_open_conversation_marks_possible_unread_consumption(self) -> None:
        """打开带未读角标的会话后明确记录角标可能消耗。"""

        with device_context(_FakeDevice, [_messages_xml(), _chat_xml()], name='b3-open') as (trace, device):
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
        with ctx('b3-row-full') as trace:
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

        with device_context(_FakeDevice, [_messages_xml(duplicate=True)], name='b3-ambiguous') as (trace, device):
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
        with device_context(_FakeDevice, [_messages_xml()], name='b1-b3-facade') as (trace, device):
            actions = BossActions(device)
            called: list[tuple[str, str]] = []
            patches = []
            for module, name, _ in methods:
                def invoke(owner, *args, deadline, operation_id, expected_ref=None, before=None, swipe_count=1, swipe_fraction=None, include_screenshot=True, listing=None, _name=name):
                    """记录薄 facade 传递的绑定对象、总截止时间和操作 ID。"""

                    self.assertIs(owner, actions)
                    self.assertIsNone(expected_ref)
                    self.assertIsNone(before)
                    self.assertIsNone(listing)
                    self.assertTrue(include_screenshot)
                    if _name == "scroll_conversations":
                        self.assertEqual(swipe_count, 1)
                        self.assertIsNone(swipe_fraction)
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
        with ctx('b3-body-labels') as trace:
            view = BossActions(_FakeDevice(trace, [xml])).read_conversation(timeout_s=2.0)
            records = Path(trace.log_path).read_text(encoding="utf-8")

        self.assertEqual(len(view.messages), 1)
        self.assertEqual(view.messages[0].direction, messages.MessageDirection.UNKNOWN)
        self.assertEqual(view.messages[0].type, messages.MessageType.TEXT)
        self.assertEqual(len(view.context_ref or ""), 64)
        self.assertIsNone(view.latest_tail_visible)
        self.assertNotIn("我方说 system 图片 latest bottom_visible 只是正文", records)

    def test_card_container_with_text_body_is_card_not_human_text(self) -> None:
        """卡片容器内的 tv_content_text 仍归类为 CARD，人工文本气泡保持 TEXT。"""

        xml = (
            '<hierarchy><node text="聊天"/><node class="android.widget.EditText"/>'
            '<node text="发送"/>'
            '<node resource-id="message_item" direction="outbound">'
            '<node resource-id="ll_card_view">'
            '<node resource-id="tv_content_text" text="合成的顶部动作请求卡片"/>'
            '</node></node>'
            '<node resource-id="message_item" direction="outbound">'
            '<node resource-id="message_text" class="android.widget.TextView">'
            '<node resource-id="tv_content_text" text="合成的人工文本气泡"/>'
            '</node></node></hierarchy>'
        )
        with ctx('b3-card-text-body') as trace:
            view = BossActions(_FakeDevice(trace, [xml])).read_conversation(timeout_s=2.0)

        self.assertEqual(len(view.messages), 2)
        self.assertEqual(view.messages[0].type, messages.MessageType.CARD)
        self.assertEqual(view.messages[0].content, "合成的顶部动作请求卡片")
        self.assertEqual(view.messages[1].type, messages.MessageType.TEXT)
        self.assertEqual(view.messages[1].content, "合成的人工文本气泡")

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

        job_target = ConversationRef(contact="张三", job="合成职位", message_id=digest)
        job_cases = (
            # 无公司时联系人+职位为身份：预览变化仍匹配，职位不同则不匹配。
            (ConversationRef(contact="张三", job="合成职位",
                             message_id=sha256("新预览".encode()).hexdigest()), True),
            (ConversationRef(contact="张三", job="其他职位", message_id=digest), False),
            (ConversationRef(contact="张三", job="合成职位"), True),
        )
        for ref, expected_match in job_cases:
            with self.subTest(job_identity=ref):
                self.assertEqual(messages.matches_conversation_ref(
                    messages.ConversationSummary(ref=ref), job_target), expected_match)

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
        with ctx('b3-unclassified-row') as trace:
            result = BossActions(_FakeDevice(trace, [xml])).read_conversation_list(timeout_s=2.0)

        self.assertEqual(len(result.items), 1)
        self.assertEqual(result.items[0].kind, messages.ConversationKind.UNKNOWN)
        self.assertEqual(result.items[0].ref.contact, "未知通知")

    def test_row_text_does_not_become_list_boundary_evidence(self) -> None:
        """会话预览里的“没有更多”不代表同时到达列表顶部或底部。"""

        xml = _messages_xml().replace('你好，最近怎么样', '没有更多')
        with ctx('b3-row-boundary-text') as trace:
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

    def test_chat_header_prefers_title_container_over_embedded_job_card(self) -> None:
        """聊天头身份限定在 cl_title；职位卡同名字段不参与。"""

        xml = (
            '<hierarchy>'
            '<node resource-id="ll_card_view">'
            '<node resource-id="tv_title" text="职位卡标题"/>'
            '<node resource-id="tv_sub_title" text="职位卡公司"/></node>'
            '<node resource-id="cl_title">'
            '<node resource-id="tv_title" text="张三"/>'
            '<node resource-id="tv_sub_title" text="示例公司"/></node>'
            '</hierarchy>'
        )
        page = page_state(PageKind.CHAT)
        with ctx('b3-chat-header-container') as trace:
            actions = BossActions(_FakeDevice(trace, [xml]))
            messages._verify_chat_identity(
                actions, xml, ConversationRef(contact="张三", company="示例公司"),
                page, "op-1",
            )
            with self.assertRaises(BossActionError) as raised:
                messages._verify_chat_identity(
                    actions, xml,
                    ConversationRef(contact="职位卡标题", company="职位卡公司"),
                    page, "op-2",
                )
        self.assertEqual(raised.exception.reason, "identity_mismatch")

    def test_agency_chat_subtitle_ignores_client_company_from_job_card(self) -> None:
        """副标题为代理/猎头角色时，职位卡客户公司不参与会话身份；直接雇员仍回退。"""

        def chat(subtitle: str) -> str:
            """构造带代理角色副标题和职位卡客户公司的聊天头。"""

            return (
                '<hierarchy>'
                '<node resource-id="cl_title">'
                '<node resource-id="tv_title" text="张三"/>'
                f'<node resource-id="tv_sub_title" text="{subtitle}"/></node>'
                '<node resource-id="ll_card_view">'
                '<node resource-id="tv_company_name" text="客户公司"/></node>'
                '</hierarchy>'
            )

        page = page_state(PageKind.CHAT)
        with ctx('b3-agency-identity') as trace:
            actions = BossActions(_FakeDevice(trace, [chat("猎头顾问")]))
            # 列表公司是代理方；聊天头只有角色，职位卡是客户公司：按联系人通过。
            messages._verify_chat_identity(
                actions, chat("猎头顾问"),
                ConversationRef(contact="张三", company="代理公司"),
                page, "op-1", require_all=True,
            )
            with self.assertRaises(BossActionError) as direct:
                messages._verify_chat_identity(
                    actions, chat("HR"),
                    ConversationRef(contact="张三", company="代理公司"),
                    page, "op-2", require_all=True,
                )
            with self.assertRaises(BossActionError) as contact:
                messages._verify_chat_identity(
                    actions, chat("猎头顾问"),
                    ConversationRef(contact="李四", company="代理公司"),
                    page, "op-3", require_all=True,
                )
        self.assertEqual(direct.exception.reason, "identity_mismatch")
        self.assertEqual(contact.exception.reason, "identity_mismatch")

    def test_chat_identity_allows_missing_company_with_matching_contact(self) -> None:
        """真实聊天头只显示联系人时，require_all 不因公司缺失拒绝。"""

        xml = (
            '<hierarchy><node resource-id="cl_title">'
            '<node resource-id="tv_title" text="张三"/>'
            '</node></hierarchy>'
        )
        page = page_state(PageKind.CHAT)
        with ctx('b3-chat-company-absent') as trace:
            actions = BossActions(_FakeDevice(trace, [xml]))
            messages._verify_chat_identity(
                actions, xml,
                ConversationRef(contact="张三", company="示例公司"),
                page, "op-1", require_all=True,
            )

    def test_chat_identity_still_requires_contact_when_company_present(self) -> None:
        """公司可见但联系人缺失时仍按 require_all 拒绝。"""

        xml = (
            '<hierarchy><node resource-id="cl_title">'
            '<node resource-id="tv_sub_title" text="示例公司"/>'
            '</node></hierarchy>'
        )
        page = page_state(PageKind.CHAT)
        with ctx('b3-chat-contact-absent') as trace:
            actions = BossActions(_FakeDevice(trace, [xml]))
            with self.assertRaises(BossActionError) as raised:
                messages._verify_chat_identity(
                    actions, xml,
                    ConversationRef(contact="张三", company="示例公司"),
                    page, "op-1", require_all=True,
                )
        self.assertEqual(raised.exception.reason, "identity_unavailable")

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
        with device_context(_FakeDevice, [listing_xml, chat_xml], name='b3-real-header') as (trace, device):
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

    def test_read_conversation_list_before_reuses_xml_with_fresh_screenshot(self) -> None:
        """传入新鲜列表 XML 时复用该 XML，仍重新截图并核对前台一次。"""

        xml = _real_structure_list_xml()
        page = PageState(PageKind.MESSAGES, "com.hpbr.bosszhipin", ".MainActivity")
        with tempfile.TemporaryDirectory() as log_dir:
            for include in (True, False):
                with self.subTest(include_screenshot=include):
                    device = _FakeDevice(
                        TraceContext.create(f"b3-list-before-{include}", log_dir=log_dir),
                        [xml],
                    )
                    result = _actions(device).read_conversation_list(
                        timeout_s=2.0, include_screenshot=include,
                        before=(page, xml),
                    )
                    calls = [call[0] for call in device.calls]
                    self.assertEqual(device.dump_count, 0)
                    self.assertEqual(calls.count("foreground"), 1)
                    self.assertEqual(calls.count("screenshot"), 1 if include else 0)
                    self.assertEqual(result.items[0].ref.contact, "合成联系人")
                    self.assertEqual(result.screenshot is not None, include)
                    if include:
                        self.assertNotEqual(
                            result.items[0].unread_evidence, "screenshot_skipped")
                    else:
                        self.assertEqual(
                            result.items[0].unread_evidence, "screenshot_skipped")

    def test_read_conversation_list_before_falls_back_on_guard_failure(self) -> None:
        """复用守卫任一不满足（含前台、页面、XML、截图或配对）都回退完整读取。"""

        good_xml = _messages_xml()
        page = PageState(PageKind.MESSAGES, "com.hpbr.bosszhipin", ".MainActivity")
        cases = (
            ("missing", None),
            ("not_tuple", "x"),
            ("page_kind", (PageState(PageKind.CHAT), good_xml)),
            ("package", (PageState(PageKind.MESSAGES, "other", ".MainActivity"), good_xml)),
            ("empty_xml", (page, " ")),
            ("corrupt_xml", (page, "<hierarchy>")),
            ("activity", (replace(page, activity=".OldActivity"), good_xml)),
            ("xml_page", (page, _chat_xml())),
        )
        with tempfile.TemporaryDirectory() as log_dir:
            for name, before in cases:
                with self.subTest(case=name):
                    device = _FakeDevice(
                        TraceContext.create(f"b3-list-before-{name}", log_dir=log_dir),
                        [good_xml],
                    )
                    result = _actions(device).read_conversation_list(
                        timeout_s=2.0, before=before,
                    )
                    self.assertEqual(device.dump_count, 1)
                    self.assertEqual(result.items[0].ref.contact, "张三")
            device = _FakeDevice(
                TraceContext.create("b3-list-before-foreground", log_dir=log_dir),
                [good_xml],
            )
            actions = _actions(device)
            with patch.object(device, "get_foreground_app", side_effect=[
                ForegroundApp("synthetic.other", ".MainActivity"),
                ForegroundApp(actions.boss_package, ".MainActivity"),
            ]):
                result = actions.read_conversation_list(
                    timeout_s=2.0, before=(page, good_xml),
                )
            self.assertEqual(device.dump_count, 1)
            self.assertEqual(result.items[0].ref.contact, "张三")
            for name, configure in (
                ("screenshot_error",
                 lambda d: setattr(d, "screenshot_error", DeviceError(
                     operation="screenshot", reason="synthetic"))),
                ("screenshot_unpaired",
                 lambda d: setattr(d, "screenshot_bytes", b"not-a-png")),
            ):
                with self.subTest(case=name):
                    structure_xml = _real_structure_list_xml()
                    device = _FakeDevice(
                        TraceContext.create(f"b3-list-before-{name}", log_dir=log_dir),
                        [structure_xml],
                    )
                    configure(device)
                    result = _actions(device).read_conversation_list(
                        timeout_s=2.0, before=(page, structure_xml),
                    )
                    calls = [call[0] for call in device.calls]
                    self.assertEqual(device.dump_count, 1)
                    self.assertEqual(calls.count("screenshot"), 2)
                    self.assertEqual(result.items[0].ref.contact, "合成联系人")
                    self.assertIsNone(result.screenshot)
                    if name == "screenshot_error":
                        self.assertEqual(
                            result.items[0].unread_evidence, "screenshot_read_failed")
                    else:
                        self.assertEqual(
                            result.items[0].unread_evidence, "screenshot_invalid")

    def test_open_conversation_reuses_fresh_listing_without_reread(self) -> None:
        """传入新鲜 listing 时点击前不整页读取/截图，仅前台核对一次并点击一次。"""

        clock = _FakeClock()
        with device_context(_FakeDevice, [_messages_xml(), _chat_xml()], name='b3-open-reuse') as (trace, device):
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
        with device_context(_FakeDevice, [_messages_xml(), _chat_xml()], name='b3-open-stale') as (trace, device):
            actions = BossActions(device)
            with patch.object(messages.time, "monotonic", clock.monotonic), \
                    patch.object(messages.time, "sleep", clock.sleep):
                listing = messages.read_conversation_list(
                    actions, deadline=1e12, operation_id="op-read",
                )
                dumps_after_list = device.dump_count
                device.activity = ".OtherActivity"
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
        with device_context(_FakeDevice, [dumps[0]], name='b3-open-retry-success') as (trace, device):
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

        with device_context(_FakeDevice, [_messages_xml()], name='b3-open-retry-fail') as (trace, device):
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
        with device_context(_FakeDevice, [_messages_xml()], name='b3-open-retry-dialog') as (trace, device):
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

    def test_locate_message_finds_by_key_and_exact_content(self) -> None:
        """按消息显式 ID 或裁剪后完全相等的正文定位唯一消息，子串不命中，零点击。"""

        chat = _send_chat_xml(outbound=("第一条", "第二条"), message_ids=("m1", "m2"))
        with device_context(_FakeDevice, [chat], name='b3-locate-found') as (trace, device):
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
        with device_context(_FakeDevice, [chat], name='b3-locate-ambiguous') as (trace, device):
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
        """非聊天页/身份不符返回对应状态；空条件只证明聊天身份，所有场景零点击。"""
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        cases = (
            ("non_chat", _messages_xml(), dict(message_key="m1"), "unsupported_page"),
            ("identity", _send_chat_xml(contact="另一位联系人"),
             dict(ref=ref, message_key="m1"), "identity_mismatch"),
            ("page_only", _send_chat_xml(), dict(ref=ref), "found"),
        )
        for case, xml, kwargs, status in cases:
            with self.subTest(case=case), device_context(_FakeDevice, [xml], name="b3-locate-" + case) as (trace, device):
                result = BossActions(device).locate_message(timeout_s=2.0, **kwargs)
                self.assertEqual(result.status, status)
                self.assertIsNone(result.message)
                self.assertFalse(any(
                    call[0] in {"tap", "swipe", "input_text", "prepare_text_input", "press_key", "long_press"}
                    for call in device.calls
                ))
                if case == "page_only":
                    self.assertEqual(result.page.kind, PageKind.CHAT)
                    self.assertEqual(result.matched_count, 0)
                    self.assertIsNone(result.target_key)

    _NON_READ_CALLS = {"tap", "long_press", "input_text", "prepare_text_input"}

    def test_locate_conversation_searches_only_bounded_list_viewports(self) -> None:
        """覆盖当前命中、单向/双向翻页、到底未找到、歧义及非列表页，均不点击。"""
        cases = (
            ("current", [_conversation_list_xml(("张三",))], "found", 0, 1, ()),
            ("up", [_conversation_list_xml(("李四",)), _conversation_list_xml(("张三",))],
             "found", 1, 1, ("down",)),
            ("both", [_conversation_list_xml(("李四",)), _conversation_list_xml(("王五",), top=True),
                      _conversation_list_xml(("张三",))], "found", 2, 1, ("down", "up")),
            ("bottom", [_conversation_list_xml(("李四",)), _conversation_list_xml(("王五",), top=True),
                        _conversation_list_xml(("赵六",), bottom=True)], "not_found", 2, 0, ("down", "up")),
            ("ambiguous", [_conversation_list_xml(("张三", "张三"))], "ambiguous", 0, 2, ()),
            ("non_list", [_send_chat_xml()], "unsupported_page", 0, 0, ()),
        )
        ref = ConversationRef(contact="张三", company="示例公司", job="后端工程师")
        for case, snapshots, status, scans, matched, directions in cases:
            with self.subTest(case=case), device_context(_FakeDevice, snapshots, name="b3-locate-" + case) as (trace, device):
                result = BossActions(device).locate_conversation(ref, timeout_s=2.0)
                self.assertEqual(result.status, status)
                self.assertEqual(result.scans, scans)
                self.assertEqual(result.matched_count, matched)
                self.assertEqual(result.page.kind, PageKind.CHAT if case == "non_list" else PageKind.MESSAGES)
                self.assertFalse(result.budget_exhausted)
                if status == "found":
                    self.assertEqual(result.summary.ref.contact, "张三")
                else:
                    self.assertIsNone(result.summary)
                self.assertFalse(any(call[0] in self._NON_READ_CALLS for call in device.calls))
                swipes = [call for call in device.calls if call[0] == "swipe"]
                self.assertEqual(len(swipes), len(directions))
                for swipe, direction in zip(swipes, directions):
                    if direction == "down":
                        self.assertLess(swipe[2], swipe[4])
                    else:
                        self.assertGreater(swipe[2], swipe[4])
                if not directions:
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
