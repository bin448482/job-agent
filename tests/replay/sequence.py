"""加载独立于 catalog v1 的帧序列与不含正文的虚拟写转移。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


SEQUENCE_VERSION = 1
POINT_TARGETS = {f"{row}_{column}" for row in ("top", "middle", "bottom")
                 for column in ("left", "center", "right")}
SIGNATURE_CATEGORIES = {
    "launch_app": ({"application"}, {None}),
    "tap": (POINT_TARGETS, {None}),
    "swipe": (POINT_TARGETS, {"up", "down", "left", "right", "stationary"}),
    "long_press": (POINT_TARGETS, {None}),
    "input_text": ({"keyboard"}, {"append", "replace"}),
    "prepare_text_input": ({"keyboard"}, {None}),
    "restore_text_input": ({"keyboard"}, {None}),
    "press_key": ({"system"}, {"BACK", "HOME", "ENTER"}),
}


class SequenceError(ValueError):
    """表示序列结构、帧引用或签名类别无效，错误不包含原始值。"""


@dataclass(frozen=True)
class WriteSignature:
    """保存写操作、区域类别与可选参数类别，不保存原始操作参数。"""

    operation: str
    target: str
    parameter: str | None = None


@dataclass(frozen=True)
class ReplaySequence:
    """保存显式帧顺序、帧索引与按来源帧绑定的转移表。"""

    frame_ids: tuple[str, ...]
    frames: dict[str, dict[str, Any]]
    transitions: dict[tuple[str, WriteSignature], str]


def signature_from_data(value: object) -> WriteSignature:
    """只接受固定类别白名单，拒绝正文或额外字段进入签名。"""

    if not isinstance(value, dict) or not {"operation", "target"} <= value.keys() \
            or value.keys() - {"operation", "target", "parameter"}:
        raise SequenceError("sequence_signature_invalid")
    operation, target, parameter = (value.get(key) for key in ("operation", "target", "parameter"))
    if not isinstance(operation, str) or operation not in SIGNATURE_CATEGORIES:
        raise SequenceError("sequence_signature_invalid")
    targets, parameters = SIGNATURE_CATEGORIES[operation]
    if not isinstance(target, str) or target not in targets \
            or (parameter is not None and not isinstance(parameter, str)) \
            or parameter not in parameters:
        raise SequenceError("sequence_signature_invalid")
    return WriteSignature(operation, target, parameter)


def validate_sequence(data: object, frames: list[dict[str, Any]]) -> ReplaySequence:
    """把序列绑定到已加载的 catalog 帧；拒绝缺顺序、未知帧与歧义转移。"""

    if not isinstance(data, dict) or type(data.get("version")) is not int \
            or data["version"] != SEQUENCE_VERSION:
        raise SequenceError("sequence_version_mismatch")
    if data.keys() - {"version", "frame_ids", "transitions"}:
        raise SequenceError("sequence_fields_invalid")
    order = data.get("frame_ids")
    if not isinstance(order, list) or not order \
            or any(not isinstance(item, str) or not item for item in order):
        raise SequenceError("sequence_order_missing")
    if len(set(order)) != len(order):
        raise SequenceError("sequence_order_duplicate")
    if not isinstance(frames, list):
        raise SequenceError("sequence_frames_invalid")
    index = {}
    for frame in frames:
        frame_id = frame.get("frame_id") if isinstance(frame, dict) else None
        if not isinstance(frame_id, str) or not frame_id or frame_id in index:
            raise SequenceError("sequence_frame_id_invalid")
        index[frame_id] = frame
    if any(frame_id not in index for frame_id in order):
        raise SequenceError("sequence_frame_missing")
    rows = data.get("transitions")
    if not isinstance(rows, list):
        raise SequenceError("sequence_transitions_invalid")
    transitions = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"from_frame", "signature", "to_frame"}:
            raise SequenceError("sequence_transition_invalid")
        source, target = row["from_frame"], row["to_frame"]
        if not isinstance(source, str) or source not in order:
            raise SequenceError("sequence_transition_source_outside")
        if not isinstance(target, str) or target not in order:
            raise SequenceError("sequence_transition_target_outside")
        key = (source, signature_from_data(row["signature"]))
        if key in transitions:
            raise SequenceError("sequence_transition_duplicate")
        transitions[key] = target
    return ReplaySequence(tuple(order), {key: index[key] for key in order}, transitions)


def load_sequence(path: Path, frames: list[dict[str, Any]]) -> ReplaySequence:
    """读取显式指定的本地序列 JSON，以调用方提供的 catalog 帧校验引用。"""

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise SequenceError("sequence_unreadable") from error
    return validate_sequence(data, frames)
