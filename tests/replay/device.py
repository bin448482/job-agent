"""提供默认只读、可显式启用离线帧转移的 Device 替身。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from actions.device.interface import (
    DeviceKey,
    DeviceOperationError,
    DeviceState,
    ForegroundApp,
    ScreenSize,
)
from actions.device.text_input import InputMethodSession
from tests.replay.sequence import ReplaySequence, SequenceError, WriteSignature


class ReplayDevice:
    """读取当前 catalog 帧，虚拟模式仅按显式转移表改变内存中的当前帧。"""

    def __init__(
        self,
        frame: dict[str, Any],
        corpus_root: Path,
        *,
        trace: Any,
        screen_size: dict[str, int] | None = None,
        device_alias: str = "replay-device",
        allow_virtual_transitions: bool = False,
        sequence: ReplaySequence | None = None,
        read_transitions: dict[str, str] | None = None,
    ) -> None:
        """绑定帧与 trace；虚拟写/读取转移仅在显式启用且序列已校验时可用。"""

        if allow_virtual_transitions and (
            sequence is None or frame.get("frame_id") not in sequence.frames
        ):
            raise SequenceError("sequence_start_frame_missing")
        if read_transitions and (
            not allow_virtual_transitions
            or sequence is None
            or any(
                not isinstance(source, str)
                or not isinstance(destination, str)
                or source not in sequence.frames
                or destination not in sequence.frames
                for source, destination in read_transitions.items()
            )
        ):
            raise SequenceError("sequence_read_transition_invalid")
        self.frame = frame
        self.corpus_root = corpus_root.resolve()
        self.trace = trace
        self.screen_size = screen_size
        self.device_alias = device_alias
        self.calls: list[str] = []
        self.allow_virtual_transitions = allow_virtual_transitions
        self.sequence = sequence
        self.virtual_calls: list[dict[str, Any]] = []
        self.read_transitions = dict(read_transitions or {})
        self.virtual_read_calls: list[dict[str, str]] = []

    def _read_path(self, kind: str) -> Path:
        """返回帧内已由 catalog 校验的本地 XML 或 PNG 路径。"""

        if kind == "xml" and self.frame.get("pair_status") == "parse_failed":
            raise DeviceOperationError(
                operation="dump_ui",
                reason="replay_parse_failed",
                effect_may_have_occurred=False,
            )
        if self.frame.get("pair_status") != "paired" or not self.frame.get("pair_id"):
            raise DeviceOperationError(
                operation={"xml": "dump_ui", "png": "screenshot"}[kind],
                reason="replay_frame_unpaired",
                effect_may_have_occurred=False,
            )
        value = self.frame.get("files", {}).get(kind)
        if not isinstance(value, str):
            raise DeviceOperationError(
                operation={"xml": "dump_ui", "png": "screenshot"}[kind],
                reason="replay_frame_unavailable",
                effect_may_have_occurred=False,
            )
        path = (self.corpus_root / value).resolve()
        if not path.is_relative_to(self.corpus_root) or not path.is_file():
            raise DeviceOperationError(
                operation={"xml": "dump_ui", "png": "screenshot"}[kind],
                reason="replay_frame_unavailable",
                effect_may_have_occurred=False,
            )
        return path

    def _read(self, operation: str) -> None:
        """记录当前帧读取，读取本身不推进序列。"""

        self.calls.append(operation)

    def _advance_read(self, operation: str) -> None:
        """在成功返回来源帧 XML 后，按显式只读转发表推进一次内存帧。"""

        source = self.frame.get("frame_id")
        if not isinstance(source, str):
            return
        destination = self.read_transitions.get(source)
        if destination is None:
            return
        self.frame = self.sequence.frames[destination]
        self.virtual_read_calls.append({
            "from_frame": source,
            "to_frame": destination,
            "operation": operation,
        })

    def _write(
        self, operation: str, target: str, parameter: str | None = None,
        *, point: tuple[int, int] | None = None, end: tuple[int, int] | None = None,
    ) -> None:
        """拒绝真实写入，或将分类签名匹配到虚拟转移并记录一次成功调用。"""

        self.calls.append(operation)
        if not self.allow_virtual_transitions:
            raise DeviceOperationError(
                operation=operation, reason="replay_write_unsupported",
                effect_may_have_occurred=False,
            )
        if point is not None:
            size = self.screen_size or self.frame.get("screen_size") or self.frame.get("device_profile")
            if not isinstance(size, dict) or any(
                type(size.get(key)) is not int or size[key] <= 0 for key in ("width", "height")
            ) or any(
                type(x) is not int or type(y) is not int
                or not 0 <= x < size["width"] or not 0 <= y < size["height"]
                for x, y in ((point, end) if end is not None else (point,))
            ):
                raise DeviceOperationError(
                    operation=operation, reason="replay_target_unavailable",
                    effect_may_have_occurred=False,
                )
            x, y = point
            row = ("top", "middle", "bottom")[y * 3 // size["height"]]
            column = ("left", "center", "right")[x * 3 // size["width"]]
            target = f"{row}_{column}"
            if end is not None:
                dx, dy = end[0] - x, end[1] - y
                if dx == dy == 0:
                    parameter = "stationary"
                elif abs(dx) > abs(dy):
                    parameter = "right" if dx > 0 else "left"
                else:
                    parameter = "down" if dy > 0 else "up"
        signature = WriteSignature(operation, target, parameter)
        source = self.frame.get("frame_id")
        destination = self.sequence.transitions.get((source, signature))
        if destination is None:
            raise DeviceOperationError(
                operation=operation, reason="replay_transition_missing",
                effect_may_have_occurred=False,
            )
        self.frame = self.sequence.frames[destination]
        self.virtual_calls.append({
            "from_frame": source, "to_frame": destination,
            "signature": {"operation": operation, "target": target, "parameter": parameter},
        })

    def get_state(self, *, timeout_s: float = 5.0) -> DeviceState:
        """报告离线回放设备可读取，且不接触 Android 连接状态。"""

        self._read("get_state")
        return DeviceState.READY

    def get_foreground_app(
        self, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
    ) -> ForegroundApp:
        """返回当前帧配对的前台信息；缺失时保留未知值。"""

        self._read("get_foreground_app")
        value = self.frame.get("foreground") or {}
        return ForegroundApp(value.get("package"), value.get("activity"))

    def get_screen_size(
        self, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
    ) -> ScreenSize:
        """返回帧元数据中的屏幕尺寸，缺失时明确报告不可用。"""

        self._read("get_screen_size")
        value = self.screen_size or self.frame.get("screen_size") or self.frame.get("device_profile")
        if not isinstance(value, dict):
            raise DeviceOperationError(
                operation="get_screen_size",
                reason="replay_metadata_unavailable",
                effect_may_have_occurred=False,
            )
        return ScreenSize(value["width"], value["height"])

    def dump_ui(self, *, timeout_s: float = 5.0, parent_operation_id: str | None = None) -> str:
        """返回当前帧的 UI XML；仅在显式只读转移命中时推进下一次读取。"""

        self._read("dump_ui")
        try:
            content = self._read_path("xml").read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            raise DeviceOperationError(
                operation="dump_ui",
                reason="replay_frame_unavailable",
                effect_may_have_occurred=False,
            ) from error
        self._advance_read("dump_ui")
        return content

    def screenshot(self, *, timeout_s: float = 5.0, parent_operation_id: str | None = None) -> bytes:
        """返回当前帧配对的 PNG 字节，重复读取不自动推进。"""

        self._read("screenshot")
        try:
            return self._read_path("png").read_bytes()
        except OSError as error:
            raise DeviceOperationError(
                operation="screenshot",
                reason="replay_frame_unavailable",
                effect_may_have_occurred=False,
            ) from error

    def launch_app(
        self, package: str, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
    ) -> None:
        """按应用类别匹配虚拟启动转移；默认拒绝。"""

        self._write("launch_app", "application")

    def tap(
        self, x: int, y: int, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
    ) -> None:
        """按当前屏幕九宫格区域匹配虚拟点击转移；默认拒绝。"""

        self._write("tap", "", point=(x, y))

    def swipe(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        duration_ms: int,
        *,
        timeout_s: float = 5.0,
        parent_operation_id: str | None = None,
    ) -> None:
        """按起点区域和主方向匹配虚拟滑动转移，忽略时长；默认拒绝。"""

        self._write("swipe", "", point=(x1, y1), end=(x2, y2))

    def long_press(
        self,
        x: int,
        y: int,
        duration_ms: int,
        *,
        timeout_s: float = 5.0,
        parent_operation_id: str | None = None,
    ) -> None:
        """按九宫格区域匹配虚拟长按转移，忽略时长；默认拒绝。"""

        self._write("long_press", "", point=(x, y))

    def input_text(
        self,
        text: str,
        *,
        method: str = "adb_input",
        keyboard_package: str | None = None,
        replace_existing: bool = False,
        timeout_s: float = 5.0,
        parent_operation_id: str | None = None,
    ) -> None:
        """按追加或替换类别匹配虚拟输入，不保留正文或输入法包名；默认拒绝。"""

        self._write("input_text", "keyboard", "replace" if replace_existing else "append")

    def prepare_text_input(
        self,
        keyboard_package: str,
        *,
        timeout_s: float = 5.0,
        parent_operation_id: str | None = None,
    ) -> InputMethodSession:
        """匹配虚拟输入法准备转移，返回纯合成恢复会话；默认拒绝。"""

        self._write("prepare_text_input", "keyboard")
        return InputMethodSession("replay.previous", "replay.selected", False, False)

    def restore_text_input(
        self,
        session: InputMethodSession,
        *,
        timeout_s: float = 5.0,
        parent_operation_id: str | None = None,
    ) -> None:
        """匹配虚拟输入法恢复转移，不保存会话中的原始值；默认拒绝。"""

        self._write("restore_text_input", "keyboard")

    def press_key(
        self, key: DeviceKey, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
    ) -> None:
        """按协议按键类别匹配虚拟转移；默认拒绝。"""

        self._write("press_key", "system", key.value if isinstance(key, DeviceKey) else None)
