"""在临时目录生成不依赖本机语料的合成帧、严格 dialog catalog 与默认操作序列。"""

from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path
from typing import Any

from tests.replay.catalog import CATALOG_VERSION
from tests.replay.sequence import SEQUENCE_VERSION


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
