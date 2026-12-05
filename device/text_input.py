"""通过显式 ADB 输入方案向当前焦点提交文本，不管理输入法或编辑器。"""

from __future__ import annotations

import base64
import shlex
import time

from .android_adb import AndroidAdbDevice, _device_operation, _validate_timeout
from .interface import DeviceOperationError

ADB_KEYBOARD_PACKAGE = "com.android.adbkeyboard"


def input_text(
    device: AndroidAdbDevice,
    text: str,
    *,
    method: str = "adb_input",
    keyboard_package: str = ADB_KEYBOARD_PACKAGE,
    timeout_s: float = 5.0,
    parent_operation_id: str | None = None,
) -> None:
    """提交文本；adb_keyboard 依赖已激活的 ADBKeyBoard，内容效果由调用方核验。"""

    started_at = time.monotonic()
    _validate_timeout(timeout_s)
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    if method not in ("adb_input", "adb_keyboard"):
        raise ValueError("unknown text input method")
    if method == "adb_keyboard" and (
        not isinstance(keyboard_package, str) or not keyboard_package.strip()
    ):
        raise ValueError("keyboard_package must be a non-empty string")
    if not text:
        return

    with _device_operation(
        device, "input_text", timeout_s=timeout_s, started_at=started_at,
        parent_operation_id=parent_operation_id,
    ) as operation_id:
        unsupported = False
        if method == "adb_input":
            unsupported = any(not (" " <= c <= "~") for c in text) or "%s" in text
            args = ["shell", "input", "text", shlex.quote(text.replace(" ", "%s"))]
        else:
            # NUL and editor control codes are outside the text contract; newline/tab remain text.
            unsupported = any((ord(c) < 32 and c not in "\n\t") or ord(c) == 127 for c in text)
            try:
                payload = base64.b64encode(text.encode("utf-8")).decode("ascii")
            except UnicodeEncodeError:
                unsupported = True
                payload = ""
            args = ["shell", "am", "broadcast", "-p", keyboard_package,
                    "-a", "ADB_INPUT_B64", "--es", "msg", payload]
        if unsupported:
            raise DeviceOperationError(operation="input_text", reason="unsupported",
                                       message="Text cannot be represented by the selected input method")
        result = device._run_device_command(
            "input_text", args, timeout_s=timeout_s, started_at=started_at,
            parent_operation_id=operation_id, may_have_side_effects=True,
        )
        if method == "adb_keyboard" and ("Error:" in result or "Exception" in result):
            raise DeviceOperationError(operation="input_text", reason="command_failed",
                                       effect_may_have_occurred=True,
                                       message="ADBKeyBoard broadcast reported a failure after dispatch")
