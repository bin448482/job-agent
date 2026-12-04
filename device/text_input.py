"""通过绑定设备的 ADB shell 向当前焦点提交可安全表示的 ASCII 文本。"""

from __future__ import annotations

import shlex
import time

from .android_adb import AndroidAdbDevice, _validate_timeout
from .interface import DeviceOperationError


def input_text(device: AndroidAdbDevice, text: str, *, timeout_s: float = 5.0) -> None:
    """向当前焦点提交可表示的 ASCII 文本，不聚焦、清空或发送内容。"""

    started_at = time.monotonic()
    _validate_timeout(timeout_s)
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    if not text:
        return

    if any(not (" " <= character <= "~") for character in text) or "%s" in text:
        trace = device.trace
        operation_id = trace.new_operation_id()
        trace.record(
            operation_id=operation_id,
            operation="input_text",
            event="start",
            device_alias=device.device_alias,
            parameters={"timeout_s": timeout_s, "text_length": len(text)},
        )
        error = DeviceOperationError(
            operation="input_text",
            reason="unsupported",
            trace_id=trace.trace_id,
            operation_id=operation_id,
            log_path=trace.log_path,
            message="Text contains characters unsupported by adb shell input text",
        )
        trace.record(
            level="ERROR",
            operation_id=operation_id,
            operation="input_text",
            event="end",
            device_alias=device.device_alias,
            status="failed",
            duration_ms=int((time.monotonic() - started_at) * 1000),
            result_summary={"effect_may_have_occurred": False},
            error_type=type(error).__name__,
            error_summary=str(error),
        )
        raise error

    adb_text = text.replace(" ", "%s")
    device._run_device_command(
        "input_text",
        ["shell", "input", "text", shlex.quote(adb_text)],
        timeout_s=timeout_s,
        started_at=started_at,
        may_have_side_effects=True,
    )
