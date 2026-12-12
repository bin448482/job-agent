"""在临时目录生成不依赖本机语料的可定长合成帧与默认操作序列。"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path
from typing import Any

from tests.replay.sequence import SEQUENCE_VERSION


def _chunk(kind: bytes, payload: bytes) -> bytes:
    """为合成 PNG 组成带长度与 CRC 的标准数据块。"""

    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(
        ">I", zlib.crc32(kind + payload),
    )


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
        png = b"\x89PNG\r\n\x1a\n" + _chunk(
            b"IHDR", struct.pack(">IIBBBBB", 3, 3, 8, 2, 0, 0, 0),
        ) + _chunk(b"IDAT", zlib.compress((b"\0" + bytes([number, 0, 0]) * 3) * 3)) \
            + _chunk(b"IEND", b"")
        (root / f"{stem}.png").write_bytes(png)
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
