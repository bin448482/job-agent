"""从绑定的 Android 设备读取前台应用、显示尺寸、UI XML 和截图。"""

from __future__ import annotations

import re
import struct
import time
import uuid
import xml.etree.ElementTree as ET
import zlib
from typing import TYPE_CHECKING

from .android_adb import _device_operation
from .interface import DeviceOperationError, ForegroundApp, ScreenSize

if TYPE_CHECKING:
    from .android_adb import AndroidAdbDevice


_COMPONENT = re.compile(r"(?P<package>[A-Za-z0-9_.$]+)/(?P<activity>[A-Za-z0-9_.$]+)")
_FOREGROUND = re.compile(
    r"\b(?:mResumedActivity|topResumedActivity|ResumedActivity)\s*[:=]\s*(?P<value>[^\r\n]*)",
    re.IGNORECASE,
)
_SIZE_LINE = re.compile(r"^\s*(Physical|Override) size:\s*(\d+)\s*x\s*(\d+)\s*$", re.IGNORECASE | re.MULTILINE)
_VIEWPORT = re.compile(r"DisplayViewport\s*\{([^{}]*)\}")
_NAMED_VIEWPORT = re.compile(r"^\s*Viewport\s+[A-Za-z_]+\s*:\s*(?P<fields>.*)$", re.IGNORECASE | re.MULTILINE)


def _invalid_output(
    device: AndroidAdbDevice,
    operation: str,
    message: str,
    *,
    effect_may_have_occurred: bool = False,
) -> DeviceOperationError:
    """构造不包含设备输出正文的结构化解析错误。"""

    return DeviceOperationError(
        operation=operation,
        reason="invalid_output",
        trace_id=device.trace.trace_id,
        log_path=device.trace.log_path,
        effect_may_have_occurred=effect_may_have_occurred,
        message=message,
    )


def _parse_foreground(device: AndroidAdbDevice, output: str) -> ForegroundApp:
    """解析 dumpsys activity 的 resumed Activity；识别不到时保留空字段。"""

    if not output.strip():
        raise _invalid_output(device, "get_foreground_app", "ADB returned empty foreground output")

    markers = list(_FOREGROUND.finditer(output))
    has_known_header = bool(re.search(r"ACTIVITY\s+(?:MANAGER|TASK MANAGER)\s+ACTIVITIES", output, re.IGNORECASE))
    if not markers and not has_known_header:
        raise _invalid_output(device, "get_foreground_app", "ADB returned unsupported foreground output")

    candidates: set[tuple[str, str]] = set()
    for marker in markers:
        value = marker.group("value").strip()
        if value.lower() in {"null", "none"}:
            continue
        component = _COMPONENT.search(value)
        if component is None:
            raise _invalid_output(device, "get_foreground_app", "ADB returned malformed foreground output")
        candidates.add((component.group("package"), component.group("activity")))

    if len(candidates) > 1:
        raise _invalid_output(device, "get_foreground_app", "ADB returned conflicting foreground activities")
    if not candidates:
        return ForegroundApp(package=None, activity=None)
    package, activity = next(iter(candidates))
    return ForegroundApp(package=package, activity=activity)


def get_foreground_app(
    device: AndroidAdbDevice, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
) -> ForegroundApp:
    """读取绑定设备可识别的前台包名和 Activity，不暴露原始诊断正文。"""

    started_at = time.monotonic()
    with _device_operation(
        device, "get_foreground_app", timeout_s=timeout_s, started_at=started_at,
        parent_operation_id=parent_operation_id,
    ) as operation_id:
        output = device._run_device_command(
            "get_foreground_app",
            ["shell", "dumpsys", "activity", "activities"],
            timeout_s=timeout_s,
            started_at=started_at,
            parent_operation_id=operation_id,
            output="text",
            may_have_side_effects=False,
        )
        return _parse_foreground(device, output)


def _parse_wm_size(device: AndroidAdbDevice, output: str) -> tuple[int, int]:
    """读取 wm size 的物理尺寸或覆盖尺寸，并拒绝缺失、损坏的值。"""

    lines = [line for line in output.splitlines() if line.strip()]
    matches = list(_SIZE_LINE.finditer(output))
    if not lines or len(matches) != len(lines):
        raise _invalid_output(device, "get_screen_size", "ADB returned malformed screen size output")

    dimensions: dict[str, tuple[int, int]] = {}
    for match in matches:
        kind = match.group(1).lower()
        size = (int(match.group(2)), int(match.group(3)))
        if min(size) <= 0 or (kind in dimensions and dimensions[kind] != size):
            raise _invalid_output(device, "get_screen_size", "ADB returned invalid screen dimensions")
        dimensions[kind] = size
    size = dimensions.get("override", dimensions.get("physical"))
    if size is None:
        raise _invalid_output(device, "get_screen_size", "ADB returned no usable screen dimensions")
    return size


def _parse_rotation(device: AndroidAdbDevice, output: str) -> int:
    """读取旧版活动 DisplayViewport 或新版命名主视口的旋转值。"""

    rotations: set[int] = set()
    for match in _VIEWPORT.finditer(output):
        viewport = match.group(1)
        if not re.search(r"\bvalid\s*=\s*true\b", viewport, re.IGNORECASE):
            continue
        if not re.search(r"\bisActive\s*=\s*true\b", viewport, re.IGNORECASE):
            continue
        if not re.search(r"\bdisplayId\s*=\s*0\b", viewport, re.IGNORECASE):
            continue
        rotation = re.search(r"\borientation\s*=\s*(\d+)\b", viewport, re.IGNORECASE)
        if rotation is None:
            raise _invalid_output(device, "get_screen_size", "ADB returned malformed display orientation")
        rotations.add(int(rotation.group(1)))

    for match in _NAMED_VIEWPORT.finditer(output):
        fields = match.group("fields")
        display_id = re.search(r"\bdisplayId\s*=\s*(\d+)\b", fields, re.IGNORECASE)
        if display_id is None or int(display_id.group(1)) != 0:
            continue
        rotation = re.search(r"\borientation\s*=\s*(\d+)\b", fields, re.IGNORECASE)
        if rotation is None:
            raise _invalid_output(device, "get_screen_size", "ADB returned malformed display orientation")
        rotations.add(int(rotation.group(1)))

    if len(rotations) != 1 or next(iter(rotations), -1) not in (0, 1, 2, 3):
        raise _invalid_output(device, "get_screen_size", "ADB returned unsupported display orientation")
    return next(iter(rotations))


def get_screen_size(
    device: AndroidAdbDevice, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
) -> ScreenSize:
    """返回旋转到当前方向后的主显示器像素尺寸。"""

    started_at = time.monotonic()
    with _device_operation(
        device, "get_screen_size", timeout_s=timeout_s, started_at=started_at,
        parent_operation_id=parent_operation_id,
    ) as operation_id:
        size_output = device._run_device_command(
            "get_screen_size",
            ["shell", "wm", "size"],
            timeout_s=timeout_s,
            started_at=started_at,
            parent_operation_id=operation_id,
            output="text",
            may_have_side_effects=False,
        )
        width, height = _parse_wm_size(device, size_output)
        rotation_output = device._run_device_command(
            "get_screen_size",
            ["shell", "dumpsys", "input"],
            timeout_s=timeout_s,
            started_at=started_at,
            parent_operation_id=operation_id,
            output="text",
            may_have_side_effects=False,
        )
        rotation = _parse_rotation(device, rotation_output)
        if rotation in (1, 3):
            width, height = height, width
        return ScreenSize(width=width, height=height)


def _png_data_size(width: int, height: int, bit_depth: int, color_type: int, interlace: int) -> int:
    """计算 PNG 解压后的扫描线字节数，包含每行的 filter 字节。"""

    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color_type]
    passes = ((0, 0, 1, 1),) if interlace == 0 else (
        (0, 0, 8, 8),
        (4, 0, 8, 8),
        (0, 4, 4, 8),
        (2, 0, 4, 4),
        (0, 2, 2, 4),
        (1, 0, 2, 2),
        (0, 1, 1, 2),
    )
    total = 0
    for x_start, y_start, x_step, y_step in passes:
        pass_width = max(0, (width - x_start + x_step - 1) // x_step)
        pass_height = max(0, (height - y_start + y_step - 1) // y_step)
        if pass_width and pass_height:
            row_size = (pass_width * channels * bit_depth + 7) // 8
            total += pass_height * (row_size + 1)
    return total


def _validate_png(device: AndroidAdbDevice, data: bytes) -> None:
    """验证 PNG 签名、图像头、数据块校验和及压缩流完整性。"""

    signature = b"\x89PNG\r\n\x1a\n"
    if not data.startswith(signature):
        raise _invalid_output(device, "screenshot", "ADB returned data without a PNG signature")

    position = len(signature)
    header_seen = data_seen = end_seen = data_closed = False
    decoder = None
    expected_data_size = decoded_size = 0
    while position < len(data):
        if position + 12 > len(data):
            raise _invalid_output(device, "screenshot", "ADB returned a truncated PNG chunk")
        length = struct.unpack_from(">I", data, position)[0]
        chunk_start = position + 4
        chunk_end = chunk_start + 4 + length
        if chunk_end + 4 > len(data):
            raise _invalid_output(device, "screenshot", "ADB returned a truncated PNG chunk")
        kind = data[chunk_start : chunk_start + 4]
        chunk = data[chunk_start + 4 : chunk_end]
        expected_crc = struct.unpack_from(">I", data, chunk_end)[0]
        if zlib.crc32(kind + chunk) & 0xFFFFFFFF != expected_crc:
            raise _invalid_output(device, "screenshot", "ADB returned a PNG with a checksum error")
        position = chunk_end + 4

        if not header_seen:
            if kind != b"IHDR" or length != 13:
                raise _invalid_output(device, "screenshot", "ADB returned a PNG without a valid header")
            width, height = struct.unpack_from(">II", chunk)
            bit_depth, color_type = chunk[8:10]
            valid_depths = {0: {1, 2, 4, 8, 16}, 2: {8, 16}, 3: {1, 2, 4, 8}, 4: {8, 16}, 6: {8, 16}}
            if (
                width <= 0
                or height <= 0
                or color_type not in valid_depths
                or bit_depth not in valid_depths[color_type]
                or chunk[10] != 0
                or chunk[11] != 0
                or chunk[12] not in (0, 1)
            ):
                raise _invalid_output(device, "screenshot", "ADB returned invalid PNG dimensions or encoding")
            expected_data_size = _png_data_size(width, height, bit_depth, color_type, chunk[12])
            header_seen = True
        elif kind == b"IHDR":
            raise _invalid_output(device, "screenshot", "ADB returned a PNG with duplicate headers")

        if kind == b"IDAT":
            if data_closed:
                raise _invalid_output(device, "screenshot", "ADB returned an invalid PNG image stream")
            if decoder is None:
                decoder = zlib.decompressobj()
            try:
                pending = chunk
                while True:
                    limit = min(65536, expected_data_size - decoded_size + 1)
                    decoded = decoder.decompress(pending, limit)
                    decoded_size += len(decoded)
                    if decoded_size > expected_data_size:
                        raise _invalid_output(device, "screenshot", "ADB returned an invalid PNG scanline length")
                    pending = decoder.unconsumed_tail
                    if not pending and len(decoded) < limit:
                        break
            except zlib.error as exc:
                raise _invalid_output(device, "screenshot", "ADB returned a corrupt PNG image stream") from exc
            if decoder.unused_data:
                raise _invalid_output(device, "screenshot", "ADB returned trailing PNG image data")
            data_seen = True
        elif kind == b"IEND":
            if (
                length != 0
                or not data_seen
                or position != len(data)
                or decoder is None
                or not decoder.eof
                or decoder.unused_data
                or decoded_size != expected_data_size
            ):
                raise _invalid_output(device, "screenshot", "ADB returned an incomplete PNG")
            end_seen = True
            break
        elif data_seen:
            data_closed = True

    if not header_seen or not data_seen or not end_seen:
        raise _invalid_output(device, "screenshot", "ADB returned an incomplete PNG")


def dump_ui(
    device: AndroidAdbDevice, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
) -> str:
    """采集并验证 UI XML；每次使用独立的设备临时文件并尝试清理。"""

    started_at = time.monotonic()
    remote_path = f"/sdcard/window_dump_{uuid.uuid4().hex}.xml"
    with _device_operation(
        device, "dump_ui", timeout_s=timeout_s, started_at=started_at,
        parent_operation_id=parent_operation_id,
    ) as operation_id:
        primary_error: BaseException | None = None
        try:
            device._run_device_command(
                "dump_ui",
                ["shell", "uiautomator", "dump", remote_path],
                timeout_s=timeout_s,
                started_at=started_at,
                parent_operation_id=operation_id,
                output="text",
                may_have_side_effects=True,
            )
            output = device._run_device_command(
                "dump_ui",
                ["exec-out", "cat", remote_path],
                timeout_s=timeout_s,
                started_at=started_at,
                parent_operation_id=operation_id,
                output="text",
                may_have_side_effects=False,
            )
            try:
                ET.fromstring(output)
            except ET.ParseError as exc:
                raise _invalid_output(
                    device,
                    "dump_ui",
                    "ADB returned invalid UI XML",
                    effect_may_have_occurred=True,
                ) from exc
            return output
        except BaseException as exc:
            primary_error = exc
            raise
        finally:
            try:
                device._run_device_command(
                    "dump_ui",
                    ["shell", "rm", "-f", remote_path],
                    timeout_s=timeout_s,
                    started_at=started_at,
                    parent_operation_id=operation_id,
                    output="text",
                    may_have_side_effects=True,
                )
            except Exception:
                if primary_error is None:
                    raise
                primary_error.add_note("UI dump temporary-file cleanup also failed")


def screenshot(
    device: AndroidAdbDevice, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
) -> bytes:
    """读取并返回绑定设备当前画面的原始 PNG 字节。"""

    started_at = time.monotonic()
    with _device_operation(
        device, "screenshot", timeout_s=timeout_s, started_at=started_at,
        parent_operation_id=parent_operation_id,
    ) as operation_id:
        output = device._run_device_command(
            "screenshot",
            ["exec-out", "screencap", "-p"],
            timeout_s=timeout_s,
            started_at=started_at,
            parent_operation_id=operation_id,
            output="bytes",
            may_have_side_effects=False,
        )
        _validate_png(device, output)
        return output
