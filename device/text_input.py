"""准备/恢复输入法并等待编辑连接，按显式ADB方案提交文本。"""

from __future__ import annotations

import base64
import re
import shlex
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from .android_adb import AndroidAdbDevice, _device_operation, _validate_timeout
from .interface import DeviceError, DeviceOperationError

ADB_KEYBOARD_PACKAGE = "com.android.adbkeyboard"
_PACKAGE_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+\Z")


@dataclass(frozen=True)
class InputMethodSession:
    """保存输入前的默认输入法及本次切换状态，供动作后恢复。"""

    previous_ime: str
    selected_ime: str
    enabled_here: bool
    changed_here: bool


def _remaining(started_at: float, timeout_s: float) -> float:
    """返回输入法准备/恢复共享预算的剩余时长。"""

    remaining = timeout_s - (time.monotonic() - started_at)
    if remaining <= 0:
        raise DeviceOperationError(operation="input_method", reason="timeout")
    return remaining


def _command(
    device: AndroidAdbDevice,
    operation: str,
    args: list[str],
    *,
    started_at: float,
    timeout_s: float,
    parent_operation_id: str | None,
    side_effect: bool = False,
) -> str:
    """执行绑定设备上的输入法管理命令，不把设备输出写入日志。"""

    output = device._run_device_command(
        operation,
        args,
        timeout_s=_remaining(started_at, timeout_s),
        started_at=started_at,
        parent_operation_id=parent_operation_id,
        may_have_side_effects=side_effect,
    )
    if not isinstance(output, str):
        raise DeviceOperationError(operation=operation, reason="invalid_output", effect_may_have_occurred=side_effect)
    return output.strip()


def prepare_input_method(
    device: AndroidAdbDevice,
    keyboard_package: str = ADB_KEYBOARD_PACKAGE,
    *,
    timeout_s: float = 5.0,
    parent_operation_id: str | None = None,
) -> InputMethodSession:
    """启用并选择 ADBKeyBoard，记录原输入法与需要恢复的变化。"""

    _validate_timeout(timeout_s)
    if not isinstance(keyboard_package, str) or not _PACKAGE_RE.fullmatch(keyboard_package):
        raise ValueError("keyboard_package must be a valid Android package name")
    started_at = time.monotonic()
    with _device_operation(
        device, "prepare_input_method", timeout_s=timeout_s, started_at=started_at,
        parent_operation_id=parent_operation_id,
    ) as operation_id:
        previous = _command(
            device, "read_default_input_method", ["shell", "settings", "get", "secure", "default_input_method"],
            started_at=started_at, timeout_s=timeout_s, parent_operation_id=operation_id,
        )
        if not previous or previous.casefold() == "null":
            raise DeviceOperationError(operation="prepare_input_method", reason="default_input_method_unavailable")
        installed = _command(
            device, "list_installed_input_methods", ["shell", "ime", "list", "-a", "-s"],
            started_at=started_at, timeout_s=timeout_s, parent_operation_id=operation_id,
        )
        candidates = tuple(
            line.strip() for line in installed.splitlines()
            if line.strip().startswith(keyboard_package + "/")
        )
        if len(candidates) != 1:
            raise DeviceOperationError(operation="prepare_input_method", reason="input_method_unavailable")
        selected = candidates[0]
        enabled = _command(
            device, "list_enabled_input_methods", ["shell", "ime", "list", "-s"],
            started_at=started_at, timeout_s=timeout_s, parent_operation_id=operation_id,
        )
        enabled_components = {line.strip() for line in enabled.splitlines() if "/" in line}
        enabled_here = selected not in enabled_components
        changed_here = selected != previous
        session = InputMethodSession(previous, selected, enabled_here, changed_here)
        try:
            if enabled_here:
                _command(
                    device, "enable_input_method", ["shell", "ime", "enable", selected],
                    started_at=started_at, timeout_s=timeout_s, parent_operation_id=operation_id,
                    side_effect=True,
                )
            if changed_here:
                _command(
                    device, "select_input_method", ["shell", "ime", "set", selected],
                    started_at=started_at, timeout_s=timeout_s, parent_operation_id=operation_id,
                    side_effect=True,
                )
            current = _command(
                device, "verify_input_method", ["shell", "settings", "get", "secure", "default_input_method"],
                started_at=started_at, timeout_s=timeout_s, parent_operation_id=operation_id,
            )
            if current != selected:
                raise DeviceOperationError(
                    operation="prepare_input_method", reason="input_method_selection_unconfirmed",
                    effect_may_have_occurred=enabled_here or changed_here,
                )
        except DeviceError as error:
            if enabled_here or changed_here:
                try:
                    restore_input_method(
                        device, session,
                        timeout_s=_remaining(started_at, timeout_s),
                        parent_operation_id=operation_id,
                    )
                    error.input_method_restore_status = "restored"
                except DeviceError:
                    error.input_method_restore_status = "failed"
                error.effect_may_have_occurred = True
            else:
                error.input_method_restore_status = "not_needed"
            raise
        return session


def restore_input_method(
    device: AndroidAdbDevice,
    session: InputMethodSession,
    *,
    timeout_s: float = 5.0,
    parent_operation_id: str | None = None,
) -> None:
    """恢复原默认输入法，并撤销本次临时启用的键盘。"""

    _validate_timeout(timeout_s)
    if not isinstance(session, InputMethodSession):
        raise ValueError("session must be an InputMethodSession")
    started_at = time.monotonic()
    with _device_operation(
        device, "restore_input_method", timeout_s=timeout_s, started_at=started_at,
        parent_operation_id=parent_operation_id,
    ) as operation_id:
        if session.changed_here:
            _command(
                device, "restore_input_method", ["shell", "ime", "set", session.previous_ime],
                started_at=started_at, timeout_s=timeout_s, parent_operation_id=operation_id,
                side_effect=True,
            )
        current = _command(
            device, "verify_input_method_restore", ["shell", "settings", "get", "secure", "default_input_method"],
            started_at=started_at, timeout_s=timeout_s, parent_operation_id=operation_id,
        )
        if current != session.previous_ime:
            raise DeviceOperationError(
                operation="restore_input_method", reason="input_method_restore_unconfirmed",
                effect_may_have_occurred=session.changed_here,
            )
        if session.enabled_here:
            _command(
                device, "disable_temporary_input_method", ["shell", "ime", "disable", session.selected_ime],
                started_at=started_at, timeout_s=timeout_s, parent_operation_id=operation_id,
                side_effect=True,
            )


def input_text(
    device: AndroidAdbDevice,
    text: str,
    *,
    method: str = "adb_input",
    keyboard_package: str = ADB_KEYBOARD_PACKAGE,
    replace_existing: bool = False,
    timeout_s: float = 5.0,
    parent_operation_id: str | None = None,
) -> None:
    """等待ADB键盘编辑连接后提交文本；仅显式重试可先清空，效果由调用方核验。"""

    started_at = time.monotonic()
    _validate_timeout(timeout_s)
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    if method not in ("adb_input", "adb_keyboard"):
        raise ValueError("unknown text input method")
    if replace_existing and method != "adb_keyboard":
        raise ValueError("replace_existing requires adb_keyboard")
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
        if method == "adb_keyboard":
            _wait_input_connection(device, keyboard_package, started_at=started_at,
                                   timeout_s=timeout_s, parent_operation_id=operation_id)
            if replace_existing:
                cleared = _command(device, "clear_retry_input",
                                   ["shell", "am", "broadcast", "-p", keyboard_package, "-a", "ADB_CLEAR_TEXT"],
                                   started_at=started_at, timeout_s=timeout_s,
                                   parent_operation_id=operation_id, side_effect=True)
                if "Error:" in cleared or "Exception" in cleared:
                    raise DeviceOperationError(operation="input_text", reason="clear_input_failed", effect_may_have_occurred=True)
        result = device._run_device_command(
            "input_text", args, timeout_s=timeout_s, started_at=started_at,
            parent_operation_id=operation_id, may_have_side_effects=True,
        )
        if method == "adb_keyboard" and ("Error:" in result or "Exception" in result):
            raise DeviceOperationError(operation="input_text", reason="command_failed",
                                       effect_may_have_occurred=True,
                                       message="ADBKeyBoard broadcast reported a failure after dispatch")


def _wait_input_connection(device: AndroidAdbDevice, keyboard_package: str, *,
                           started_at: float, timeout_s: float, parent_operation_id: str) -> None:
    """最多等5秒确认当前键盘及编辑焦点，避免焦点尚未连接时广播丢失。"""
    wait_started = time.monotonic()
    wait_end = min(started_at + timeout_s, wait_started + 5.0)
    while time.monotonic() < wait_end:
        state = _command(device, "read_input_connection", ["shell", "dumpsys", "input_method"],
                         started_at=started_at, timeout_s=min(timeout_s, wait_end-started_at),
                         parent_operation_id=parent_operation_id)
        selected = re.search(r"mCurMethodId\s*=\s*" + re.escape(keyboard_package) + r"/", state)
        served = re.search(r"mServedView\s*=\s*[^\r\n]*EditText", state, re.IGNORECASE)
        focused = bool(served)
        if selected and not focused:
            xml = device.dump_ui(timeout_s=_remaining(started_at, min(timeout_s, wait_end-started_at)),
                                 parent_operation_id=parent_operation_id)
            focused = any('edittext' in node.attrib.get('class', '').casefold()
                          and node.attrib.get('focused', '').casefold() == 'true'
                          for node in ET.fromstring(xml).iter())
        if selected and focused and time.monotonic()-wait_started >= 0.7:
            return
        remaining = wait_end-time.monotonic()
        if remaining > 0:
            time.sleep(min(0.25, remaining))
    raise DeviceOperationError(operation="input_text", reason="input_connection_unconfirmed")
