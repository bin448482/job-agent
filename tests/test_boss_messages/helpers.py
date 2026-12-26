"""提供拆分后 BOSS 消息测试文件共享的合成 XML/PNG、假设备与假时钟。"""

from __future__ import annotations

import html
import struct
import zlib

from functools import lru_cache

from actions.device.trace import TraceContext
from tests.support.clock import FakeClock
from tests.support.fakes import SnapshotDevice
from tests.support.xml import (
    chat_page,
    detail_page,
    node,
)


_REPLAY_MESSAGE_FRAME_ID = "3eaf8c63d3422913"
_FakeClock = FakeClock


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    """编码合成 PNG 数据块及 CRC。"""

    body = kind + data
    return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)


@lru_cache(maxsize=1)
def _blank_screen_png() -> bytes:
    """创建不含角标的合成全白设备截图；压缩级别 3 保持像素不变且解压更快。"""

    width, height = 1080, 2400
    row = b"\x00" + b"\xff\xff\xff" * width
    pixels = row * height
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", header) + _png_chunk(
        b"IDAT", zlib.compress(pixels, 3)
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


def _generic_overlay_fields_xml() -> str:
    """构造聊天卡片/详情中也可能出现的通用 tv_desc/tv_reason/btn_go/iv_close 字段。"""

    rid = "com.hpbr.bosszhipin:id/"
    return (
        node(resource_id=rid + "tv_desc", class_="android.widget.TextView",
             text="合成职位描述摘要", bounds="[55,600][900,660]")
        + node(resource_id=rid + "tv_reason", class_="android.widget.TextView",
               text="合成推荐理由", bounds="[55,680][900,740]")
        + node(resource_id=rid + "btn_go", class_="android.widget.TextView",
               clickable="true", text="查看详情", bounds="[100,780][320,850]")
        + node(resource_id=rid + "iv_close", class_="android.widget.ImageView",
               clickable="true", bounds="[942,780][1025,863]")
    )


def _generic_overlay_chat_xml(**kwargs) -> str:
    """构造含通用覆盖字段但没有不匹配标题的普通聊天页。"""

    xml = _send_chat_xml(**kwargs)
    return xml.replace(
        '<node text="聊天"/>',
        '<node text="聊天"/>' + _generic_overlay_fields_xml(),
        1,
    )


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


def _job_match_popup_xml(
    *,
    title: str | None = "与职位要求不匹配",
    include_close: bool = True,
    close_clickable: bool = True,
    duplicate_close: bool = False,
    close_bounds: str = "[942,1797][1025,1880]",
    include_desc: bool = True,
    desc: str = "开聊该职位，得到回复的概率较低，建议完善简历或沟通其他职位",
    include_reason: bool = True,
    include_btn_go: bool = True,
) -> str:
    """构造与真机字段结构一致的“与职位要求不匹配”合成建议弹层节点。"""

    rid = "com.hpbr.bosszhipin:id/"
    parts: list[str] = []
    if title is not None:
        parts.append(node(
            resource_id=rid + "tv_title", class_="android.widget.TextView",
            text=title, bounds="[55,1797][1025,1865]",
        ))
    if include_close:
        parts.append(node(
            resource_id=rid + "iv_close", class_="android.widget.ImageView",
            clickable="true" if close_clickable else "false",
            bounds=close_bounds,
        ))
        if duplicate_close:
            parts.append(node(
                resource_id=rid + "iv_close", class_="android.widget.ImageView",
                clickable="true", bounds="[942,1880][1025,1963]",
            ))
    if include_desc:
        parts.append(node(
            resource_id=rid + "tv_desc", class_="android.widget.TextView",
            text=desc, bounds="[55,1900][900,1950]",
        ))
    if include_reason:
        parts.append(node(
            resource_id=rid + "tv_reason", class_="android.widget.TextView",
            text="完善产品经理相关工作经验", bounds="[55,1970][900,2020]",
        ))
    if include_btn_go:
        parts.append(node(
            resource_id=rid + "btn_go", class_="android.widget.TextView",
            clickable="true", text="去补充", bounds="[851,2032][1025,2109]",
        ))
    return (
        '<node resource-id="com.hpbr.bosszhipin:id/cl_match_sheet" '
        'class="android.widget.FrameLayout" bounds="[0,1700][1080,2350]">'
        + "".join(parts) + '</node>'
    )


def _mismatch_detail_xml(
    *,
    title: str = "后端工程师",
    company: str = "示例公司",
    recruiter: str = "张三",
    action: str = "立即沟通",
    include_action: bool = True,
    include_popup: bool = True,
    popup_title: str | None = "与职位要求不匹配",
    **popup_overrides,
) -> str:
    """构造完整职位详情页并按需叠加不匹配建议弹层，供动作与恢复回归使用。"""

    fields = node(resource_id="tv_job_name", text=title)
    fields += node(resource_id="tv_com_name", text=company)
    fields += node(resource_id="tv_boss_name", text=recruiter)
    fields += node(resource_id="tv_description", text="合成职位描述内容")
    if include_action:
        fields += node(
            resource_id="btn_chat", clickable="true", text=action,
            bounds="[400,1900][700,2050]",
        )
    xml = detail_page(
        fields, before=node(text="职位描述"),
        viewport_attributes=dict(resource_id="rv_list", bounds="[0,100][1080,2200]"),
    )
    if include_popup:
        xml = xml.replace(
            "</hierarchy>",
            _job_match_popup_xml(title=popup_title, **popup_overrides) + "</hierarchy>",
        )
    return xml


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
        self.swipe_durations: list[int] = []

    def _record(self, name, *args, timeout_s, parent_operation_id):
        """保持 B3 无屏幕尺寸记录、滚动参数不含时长的既有合同。"""
        if name != "screen_size":
            if name == "swipe":
                self.swipe_durations.append(args[4])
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
