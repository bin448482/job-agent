"""在临时目录生成不依赖本机语料的合成帧、严格 dialog catalog 与默认操作序列。"""

from __future__ import annotations

import json
import struct
import zlib
from html import escape
from pathlib import Path
from typing import Any

from tests.replay.catalog import CATALOG_VERSION
from tests.replay.sequence import SEQUENCE_VERSION


SYNTHETIC_PACKAGE = "synthetic.package"
SYNTHETIC_ACTIVITY = "synthetic.Activity"
SYNTHETIC_CHAT_ACTIVITY = "synthetic.ChatRoomActivity"
SYNTHETIC_DETAIL_ACTIVITY = "synthetic.BossJobPagerActivity"
SYNTHETIC_LOADING_ACTIVITY = "synthetic.LoadingActivity"
SYNTHETIC_CONTACT = "合成招聘者"
SYNTHETIC_COMPANY = "虚构样例公司"
SYNTHETIC_INLINE_TITLE = "我想要一份您的附件简历，您是否同意"
Bounds = str | tuple[int, int, int, int] | None


def _bounds_text(value: Bounds) -> str | None:
    """把边界字符串或整数四元组规范化为 Android bounds 文本。"""

    if value is None:
        return None
    if isinstance(value, tuple):
        left, top, right, bottom = value
        return f"[{left},{top}][{right},{bottom}]"
    return value


def _chunk(kind: bytes, payload: bytes) -> bytes:
    """为合成 PNG 组成带长度与 CRC 的标准数据块。"""

    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(
        ">I", zlib.crc32(kind + payload),
    )


def _synthetic_png(red: int) -> bytes:
    """生成指定首个通道值的 3x3 最小有效合成 PNG。"""

    return b"\x89PNG\r\n\x1a\n" + _chunk(
        b"IHDR", struct.pack(">IIBBBBB", 3, 3, 8, 2, 0, 0, 0),
    ) + _chunk(b"IDAT", zlib.compress((b"\0" + bytes([red, 0, 0]) * 3) * 3)) \
        + _chunk(b"IEND", b"")


def synthetic_dialog_xml(
    *,
    include_dialog: bool = True,
    clickable: bool = True,
    include_bounds: bool = True,
    duplicate_confirm: bool = False,
    background_clickable: bool = False,
) -> str:
    """构造纯合成 dialog 层级，覆盖严格帧以及缺失、歧义和弹窗范围边界。"""

    def button(label: str, resource: str, bounds: str) -> str:
        """构造一个可选可点击与边界的合成按钮节点。"""
        attrs = [f'resource-id="synthetic:id/{resource}"', f'text="{label}"']
        if clickable:
            attrs.append('clickable="true"')
        if include_bounds:
            attrs.append(f'bounds="{bounds}"')
        return f'<node {" ".join(attrs)}/>'

    background = (
        '<node resource-id="synthetic:id/background_action" text="合成背景" '
        'clickable="true" bounds="[20,20][220,120]"/>'
        if background_clickable else ""
    )
    dialog = ""
    if include_dialog:
        cancel = button("取消", "dialog_cancel", "[140,1300][500,1400]")
        confirm = button("确认", "dialog_confirm", "[580,1300][940,1400]")
        if duplicate_confirm:
            confirm += button("确认", "dialog_confirm", "[580,1300][940,1400]")
        dialog = (
            '<node resource-id="synthetic:id/dialog_root" bounds="[60,600][1020,1500]">'
            '<node resource-id="synthetic:id/tv_title" text="合成提示" '
            'bounds="[120,660][960,760]"/>'
            f"{cancel}{confirm}"
            "</node>"
        )
    return f"<hierarchy>{background}{dialog}</hierarchy>"


def synthetic_dialog_catalog(root: Path) -> Path:
    """在临时目录写入严格 dialog 合成帧、最小 PNG 与可校验 catalog 并返回路径。"""

    xml_name = "dialog-synthetic.xml"
    png_name = "dialog-synthetic.png"
    (root / xml_name).write_text(synthetic_dialog_xml(), encoding="utf-8")
    (root / png_name).write_bytes(_synthetic_png(0))
    catalog = {
        "version": CATALOG_VERSION,
        "runs": [{
            "run_id": "synthetic-dialog-run",
            "scenario": "synthetic_dialog",
            "source_dir": ".",
            "producer": "unread_visual",
            "device_profile": {"width": 1080, "height": 2400},
            "frames": [{
                "frame_id": "dialog-synthetic-1",
                "seq": 1,
                "pair_status": "paired",
                "pair_id": "dialog-synthetic-1",
                "files": {"xml": xml_name, "png": png_name},
                "foreground": {
                    "package": "synthetic.package",
                    "activity": "synthetic.DialogActivity",
                },
                "page_type": "dialog",
                "label_confidence": "confirmed",
                "boundary": {
                    "step_id": "dialog-synthetic-1",
                    "phase": "synthetic",
                    "is_step_start": True,
                    "is_step_end": True,
                },
            }],
        }],
    }
    path = root / "catalog.json"
    path.write_text(json.dumps(catalog), encoding="utf-8")
    return path


def synthetic_sequence(
    root: Path, *, frame_count: int = 9,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """默认生成九帧与八种写转移；图预演可扩充帧数后自定义转移表。"""

    frames = []
    for number in range(frame_count):
        stem = f"synthetic-{number}"
        (root / f"{stem}.xml").write_text(
            f'<hierarchy><node resource-id="synthetic:id/frame_{number}" /></hierarchy>',
            encoding="utf-8",
        )
        (root / f"{stem}.png").write_bytes(_synthetic_png(number))
        frames.append({
            "frame_id": stem, "seq": number + 1, "pair_status": "paired", "pair_id": stem,
            "files": {"xml": f"{stem}.xml", "png": f"{stem}.png"},
            "foreground": {"package": "synthetic.package", "activity": f"Frame{number}"},
            "screen_size": {"width": 3, "height": 3},
            "page_type": "other", "label_confidence": "inferred",
            "boundary": {"step_id": stem, "phase": "synthetic",
                         "is_step_start": True, "is_step_end": True},
        })
    signatures = (
        ("launch_app", "application", None), ("tap", "middle_center", None),
        ("swipe", "bottom_center", "up"), ("long_press", "top_left", None),
        ("prepare_text_input", "keyboard", None), ("input_text", "keyboard", "replace"),
        ("restore_text_input", "keyboard", None), ("press_key", "system", "BACK"),
    )
    return frames, {
        "version": SEQUENCE_VERSION,
        "frame_ids": [frame["frame_id"] for frame in frames],
        "transitions": [{
            "from_frame": frames[number]["frame_id"], "to_frame": frames[number + 1]["frame_id"],
            "signature": {"operation": operation, "target": target, "parameter": parameter},
        } for number, (operation, target, parameter) in enumerate(signatures)],
    }


def synthetic_generic_overlay_fields_xml(
    *,
    width: int = 300,
    height: int = 450,
    desc: str = "合成职位描述摘要",
    reason: str = "合成推荐理由",
    go_label: str = "查看详情",
    close_clickable: bool = True,
) -> str:
    """构造普通聊天或详情页中也会出现的通用 tv_desc/tv_reason/btn_go/iv_close 字段。"""

    desc_bounds = _bounds_text((10, height - 220, width - 10, height - 190))
    reason_bounds = _bounds_text((10, height - 180, width - 10, height - 150))
    go_bounds = _bounds_text((10, height - 140, max(11, min(width - 60, 100)), height - 100))
    close_bounds = _bounds_text((max(11, width - 40), height - 140, width - 10, height - 100))
    return (
        f'<node resource-id="synthetic:id/tv_desc" class="android.widget.TextView" '
        f'text="{escape(desc)}" bounds="{desc_bounds}" />'
        f'<node resource-id="synthetic:id/tv_reason" class="android.widget.TextView" '
        f'text="{escape(reason)}" bounds="{reason_bounds}" />'
        f'<node resource-id="synthetic:id/btn_go" class="android.widget.TextView" '
        f'clickable="true" text="{escape(go_label)}" bounds="{go_bounds}" />'
        f'<node resource-id="synthetic:id/iv_close" class="android.widget.ImageView" '
        f'clickable="{"true" if close_clickable else "false"}" bounds="{close_bounds}" />'
    )


def synthetic_inline_attachment_card_xml(
    *,
    width: int = 300,
    include_title: bool = True,
    duplicate_title: bool = False,
    duplicate_consent: bool = False,
    consent_clickable: bool = True,
    consent_label: str = "同意",
    reject_label: str = "拒绝",
) -> str:
    """构造消息流内嵌附件简历请求卡，默认唯一标题与唯一可点击「同意」按钮。"""

    title_bounds = _bounds_text((20, 90, width - 20, 125))
    reject_bounds = _bounds_text((20, 135, max(21, width // 2 - 5), 190))
    consent_bounds = _bounds_text((max(20, width // 2 + 5), 135, width - 20, 190))
    second_consent_bounds = _bounds_text((max(20, width // 2 + 5), 200, width - 20, 255))

    title = (
        f'<node resource-id="synthetic:id/tv_text" '
        f'text="{escape(SYNTHETIC_INLINE_TITLE)}" bounds="{title_bounds}" />'
        if include_title else ""
    )
    if include_title and duplicate_title:
        title += (
            f'<node resource-id="synthetic:id/tv_text" '
            f'text="{escape(SYNTHETIC_INLINE_TITLE)}" bounds="{title_bounds}" />'
        )
    left = (
        f'<node resource-id="synthetic:id/tv_dialog_btn_left" text="{escape(reject_label)}" '
        f'clickable="true" bounds="{reject_bounds}" />'
    )
    consent = (
        f'<node resource-id="synthetic:id/tv_dialog_btn_right" text="{escape(consent_label)}" '
        f'clickable="{"true" if consent_clickable else "false"}" '
        f'bounds="{consent_bounds}" />'
    )
    if duplicate_consent:
        consent += (
            f'<node resource-id="synthetic:id/tv_dialog_btn_right" '
            f'text="{escape(consent_label)}" clickable="true" '
            f'bounds="{second_consent_bounds}" />'
        )
    card_bounds = _bounds_text((10, 80, width - 10, 270))
    return (
        f'<node resource-id="synthetic:id/ll_card_view" bounds="{card_bounds}">'
        f'{title}'
        '<node resource-id="synthetic:id/ll_more_button_view">'
        '<node resource-id="synthetic:id/ll_two_button_view">'
        f'{left}{consent}'
        "</node></node></node>"
    )


def synthetic_chat_entry(
    kind: str,
    *,
    message_id: str | None = None,
    text: str | None = None,
    bounds: Bounds = None,
) -> str:
    """构造聊天视口单条消息节点，覆盖文本、系统/日期、卡片与空卡片残片。"""

    if kind not in {"inbound", "outbound", "system", "date", "card", "unknown_card", "empty_card"}:
        raise ValueError("unsupported synthetic chat entry kind")
    attrs = ['resource-id="synthetic:id/message_item"']
    if message_id is not None:
        attrs.append(f'message-id="{escape(message_id)}"')
    bounds_value = _bounds_text(bounds)
    if bounds_value is not None:
        attrs.append(f'bounds="{bounds_value}"')
    if kind in {"inbound", "outbound"}:
        attrs.append(f'direction="{kind}"')
        body = text if text is not None else ("合成入站消息" if kind == "inbound" else "合成出站消息")
        child = (
            f'<node resource-id="synthetic:id/tv_content_text" '
            f'text="{escape(body)}" />'
        )
    elif kind == "system":
        attrs.append('direction="system"')
        child = (
            f'<node resource-id="synthetic:id/tv_content_text" '
            f'text="{escape(text if text is not None else "合成系统提示")}" />'
        )
    elif kind == "date":
        attrs.append('direction="system"')
        child = (
            f'<node resource-id="synthetic:id/tv_content_text" '
            f'text="{escape(text if text is not None else "12-25 08:40 合成日期分隔")}" />'
        )
    elif kind == "card":
        attrs.append('direction="outbound"')
        attrs.append('type="card"')
        child = (
            '<node resource-id="synthetic:id/ll_card_view">'
            f'<node resource-id="synthetic:id/tv_content_text" '
            f'text="{escape(text if text is not None else "合成职位卡片")}" />'
            "</node>"
        )
    elif kind == "unknown_card":
        attrs.append('type="card"')
        child = (
            '<node resource-id="synthetic:id/ll_card_view">'
            f'<node resource-id="synthetic:id/tv_content_text" '
            f'text="{escape(text if text is not None else "合成未知方向卡片")}" />'
            "</node>"
        )
    else:
        attrs.append('type="card"')
        child = '<node resource-id="synthetic:id/ll_card_view" />'
    return f'<node {" ".join(attrs)}>{child}</node>'


def synthetic_chat_xml(
    *,
    width: int = 300,
    height: int = 450,
    contact: str = SYNTHETIC_CONTACT,
    company: str = SYNTHETIC_COMPANY,
    messages: tuple[str, ...] | None = None,
    root_bounds: Bounds = None,
    recycler_bounds: Bounds = None,
    include_header: bool = True,
    include_input: bool = True,
    input_text: str = "",
    at_bottom: bool | None = True,
    at_top: bool = False,
    generic_overlay_fields: bool = False,
    inline_attachment: bool = False,
    inline_attachment_title: bool = True,
    inline_attachment_duplicate_title: bool = False,
    inline_attachment_duplicate_consent: bool = False,
    inline_attachment_clickable: bool = True,
) -> str:
    """构造参数化合成聊天视口，覆盖消息几何边界、卡片/系统行与通用覆盖字段。"""

    root_text = _bounds_text((0, 0, width, height) if root_bounds is None else root_bounds)
    recycler_text = _bounds_text(
        (0, 50, width, height - 110) if recycler_bounds is None else recycler_bounds,
    )
    root_attrs = ""
    if root_text is not None:
        root_attrs += f' bounds="{root_text}"'
    if at_bottom is not None:
        root_attrs += f' at-bottom="{"true" if at_bottom else "false"}"'
    if at_top:
        root_attrs += ' at-top="true"'
    recycler_attrs = f' bounds="{recycler_text}"' if recycler_text is not None else ""
    header = (
        f'<node resource-id="synthetic:id/chat_header_contact" text="{escape(contact)}" />'
        f'<node resource-id="synthetic:id/chat_header_company" text="{escape(company)}" />'
        if include_header else ""
    )
    overlay = (
        synthetic_generic_overlay_fields_xml(width=width, height=height)
        if generic_overlay_fields else ""
    )
    if messages is None:
        messages = (
            synthetic_chat_entry(
                "inbound", message_id="synthetic-inbound",
                text="合成入站消息", bounds=(10, 70, width - 10, 130),
            ),
            synthetic_chat_entry(
                "outbound", message_id="synthetic-outbound",
                text="合成出站消息", bounds=(10, 150, width - 10, 210),
            ),
        )
    rows = "".join(messages)
    if inline_attachment:
        rows += synthetic_inline_attachment_card_xml(
            width=width,
            include_title=inline_attachment_title,
            duplicate_title=inline_attachment_duplicate_title,
            duplicate_consent=inline_attachment_duplicate_consent,
            consent_clickable=inline_attachment_clickable,
        )
    controls = ""
    if include_input:
        input_top = height - 80
        input_bottom = height - 30
        controls = (
            f'<node class="android.widget.EditText" resource-id="synthetic:id/edit_text" '
            f'text="{escape(input_text)}" '
            f'bounds="[10,{input_top}][{max(11, width - 80)},{input_bottom}]" />'
            f'<node resource-id="synthetic:id/btn_send" text="发送" clickable="true" '
            f'bounds="[{max(11, width - 70)},{input_top}][{width - 10},{input_bottom}]" />'
        )
    recycler = (
        '<node resource-id="synthetic:id/mRecycleView" '
        f'class="androidx.recyclerview.widget.RecyclerView" scrollable="true" '
        f'{recycler_attrs}>{rows}</node>'
    )
    return f"<hierarchy{root_attrs}>{header}{overlay}{recycler}{controls}</hierarchy>"


def synthetic_job_detail_xml(
    *,
    width: int = 300,
    height: int = 450,
    title: str = "合成职位",
    company: str = "虚构公司",
    recruiter: str = "合成招聘者",
    generic_overlay_fields: bool = False,
    suggestion_layer: bool = False,
    suggestion_title: str | None = "与职位要求不匹配",
    suggestion_description: str = "开聊该职位，得到回复的概率较低，建议完善简历或沟通其他职位",
    include_suggestion_close: bool = True,
    suggestion_close_clickable: bool = True,
    duplicate_suggestion_close: bool = False,
) -> str:
    """构造职位详情页，可选通用覆盖字段或不匹配建议层；默认二者均不叠加。"""

    root_bounds = _bounds_text((0, 0, width, height))
    close_bounds = _bounds_text((width - 60, height - 250, width - 20, height - 210))
    duplicate_close_bounds = _bounds_text((width - 60, height - 300, width - 20, height - 260))
    fields = (
        f'<node resource-id="synthetic:id/tv_job_name" text="{escape(title)}" />'
        f'<node resource-id="synthetic:id/tv_com_name" text="{escape(company)}" />'
        f'<node resource-id="synthetic:id/tv_boss_name" text="{escape(recruiter)}" />'
        f'<node resource-id="synthetic:id/tv_description" text="合成职位描述内容" />'
        f'<node resource-id="synthetic:id/btn_chat" clickable="true" text="立即沟通" '
        f'bounds="[{max(10, width - 90)},{height - 80}][{width - 20},{height - 40}]" />'
    )
    body = (
        '<node text="职位描述" /><node text="任职要求" />'
        f'<node resource-id="synthetic:id/rv_list" bounds="[0,80][{width},{height - 100}]">'
        f'{fields}</node>'
    )
    if generic_overlay_fields:
        body += synthetic_generic_overlay_fields_xml(width=width, height=height)
    if suggestion_layer:
        parts: list[str] = []
        if suggestion_title is not None:
            title_bounds = _bounds_text((20, height - 270, width - 20, height - 235))
            parts.append(
                f'<node resource-id="synthetic:id/tv_title" '
                f'text="{escape(suggestion_title)}" bounds="{title_bounds}" />',
            )
        if include_suggestion_close:
            parts.append(
                f'<node resource-id="synthetic:id/iv_close" class="android.widget.ImageView" '
                f'clickable="{"true" if suggestion_close_clickable else "false"}" '
                f'bounds="{close_bounds}" />',
            )
            if duplicate_suggestion_close:
                parts.append(
                    f'<node resource-id="synthetic:id/iv_close" class="android.widget.ImageView" '
                    f'clickable="true" bounds="{duplicate_close_bounds}" />',
                )
        desc_bounds = _bounds_text((20, height - 225, width - 20, height - 195))
        reason_bounds = _bounds_text((20, height - 190, width - 20, height - 160))
        go_bounds = _bounds_text((width - 100, height - 150, width - 20, height - 110))
        parts.append(
            f'<node resource-id="synthetic:id/tv_desc" class="android.widget.TextView" '
            f'text="{escape(suggestion_description)}" bounds="{desc_bounds}" />',
        )
        parts.append(
            f'<node resource-id="synthetic:id/tv_reason" class="android.widget.TextView" '
            'text="完善合成岗位相关经历" '
            f'bounds="{reason_bounds}" />',
        )
        parts.append(
            f'<node resource-id="synthetic:id/btn_go" class="android.widget.TextView" '
            f'clickable="true" text="去补充" bounds="{go_bounds}" />',
        )
        body += (
            '<node resource-id="synthetic:id/cl_match_sheet" class="android.widget.FrameLayout" '
            f'bounds="[0,{max(0, height - 280)}][{width},{height}]">'
            f'{"".join(parts)}</node>'
        )
    return f'<hierarchy bounds="{root_bounds}">{body}</hierarchy>'


def synthetic_unknown_page_xml(
    *, width: int = 300, height: int = 450, text: str = "加载中",
) -> str:
    """构造 BOSS 包内暂态加载页，供有界重读后进入目标页的合成序列使用。"""

    root_bounds = _bounds_text((0, 0, width, height))
    return (
        f'<hierarchy bounds="{root_bounds}">'
        f'<node resource-id="synthetic:id/tv_loading" text="{escape(text)}" />'
        "</hierarchy>"
    )


def synthetic_frame(
    frame_id: str,
    xml: str,
    *,
    package: str = SYNTHETIC_PACKAGE,
    activity: str = SYNTHETIC_ACTIVITY,
    page_type: str = "other",
    label_confidence: str = "confirmed",
    width: int = 300,
    height: int = 450,
    screen_size: bool = True,
) -> dict[str, Any]:
    """构造一份纯合成配对帧规格；临时 catalog 构建器负责写入 XML/PNG 与元数据。"""

    frame: dict[str, Any] = {
        "frame_id": frame_id,
        "seq": None,
        "pair_status": "paired",
        "pair_id": frame_id,
        "files": {"xml": f"{frame_id}.xml", "png": f"{frame_id}.png"},
        "foreground": {"package": package, "activity": activity},
        "page_type": page_type,
        "label_confidence": label_confidence,
        "boundary": {
            "step_id": frame_id, "phase": "synthetic",
            "is_step_start": True, "is_step_end": True,
        },
        "xml": xml,
    }
    if screen_size:
        frame["screen_size"] = {"width": width, "height": height}
    return frame


def synthetic_catalog(
    root: Path,
    frames: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    *,
    run_id: str = "synthetic-structure-run",
    scenario: str = "synthetic_structure",
    producer: str = "unread_visual",
    device_profile: dict[str, int] | None = None,
    catalog_name: str = "catalog.json",
) -> Path:
    """在临时目录写入合成帧 XML/最小 PNG 并生成可校验的 v1 catalog。"""

    rows: list[dict[str, Any]] = []
    for index, raw_frame in enumerate(frames):
        frame = dict(raw_frame)
        xml = frame.pop("xml")
        frame_id = frame["frame_id"]
        files = dict(frame.get("files") or {})
        xml_name = files.get("xml") or f"{frame_id}.xml"
        png_name = files.get("png") or f"{frame_id}.png"
        for name in (xml_name, png_name):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / xml_name).write_text(xml, encoding="utf-8")
        (root / png_name).write_bytes(_synthetic_png(index))
        frame["files"] = {**files, "xml": xml_name, "png": png_name}
        frame["seq"] = frame.get("seq") if isinstance(frame.get("seq"), int) else index + 1
        rows.append(frame)
    run: dict[str, Any] = {
        "run_id": run_id,
        "scenario": scenario,
        "source_dir": ".",
        "producer": producer,
        "frames": rows,
    }
    if device_profile is not None:
        run["device_profile"] = device_profile
    path = root / catalog_name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": CATALOG_VERSION, "runs": [run]}), encoding="utf-8")
    return path


def synthetic_sequence_file(
    root: Path,
    frame_ids: list[str] | tuple[str, ...],
    transitions: list[tuple[str, str, str, str, str | None]]
    | tuple[tuple[str, str, str, str, str | None], ...],
    *,
    filename: str = "sequence.json",
) -> Path:
    """写入纯合成显式序列 JSON，供 load_sequence/validate_sequence 校验与虚拟设备使用。"""

    data = {
        "version": SEQUENCE_VERSION,
        "frame_ids": list(frame_ids),
        "transitions": [
            {
                "from_frame": source,
                "to_frame": destination,
                "signature": {
                    "operation": operation,
                    "target": target,
                    "parameter": parameter,
                },
            }
            for source, destination, operation, target, parameter in transitions
        ],
    }
    path = root / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path
