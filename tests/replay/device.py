"""提供绑定单帧语料的只读 Device Protocol 实现。"""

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


class ReplayDevice:
    """将一个 catalog 帧作为固定观测提供给业务动作并拒绝全部写操作。"""

    def __init__(
        self,
        frame: dict[str, Any],
        corpus_root: Path,
        *,
        trace: Any,
        screen_size: dict[str, int] | None = None,
        device_alias: str = "replay-device",
    ) -> None:
        """绑定单帧文件、trace 与业务动作需要的设备别名。"""

        self.frame = frame
        self.corpus_root = corpus_root.resolve()
        self.trace = trace
        self.screen_size = screen_size
        self.device_alias = device_alias
        self.calls: list[str] = []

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
        """记录固定帧读取，不推进当前帧。"""

        self.calls.append(operation)

    def _reject_write(self, operation: str) -> None:
        """记录并以无副作用结构化错误拒绝写操作。"""

        self.calls.append(operation)
        raise DeviceOperationError(
            operation=operation,
            reason="replay_write_unsupported",
            effect_may_have_occurred=False,
        )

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
        """每次返回绑定帧的同一份 UI XML。"""

        self._read("dump_ui")
        try:
            return self._read_path("xml").read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            raise DeviceOperationError(
                operation="dump_ui",
                reason="replay_frame_unavailable",
                effect_may_have_occurred=False,
            ) from error

    def screenshot(self, *, timeout_s: float = 5.0, parent_operation_id: str | None = None) -> bytes:
        """每次返回绑定帧配对的原始 PNG 字节。"""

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
        """拒绝启动应用，回放不允许改变设备状态。"""

        self._reject_write("launch_app")

    def tap(
        self, x: int, y: int, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
    ) -> None:
        """拒绝点击，回放不允许改变设备状态。"""

        self._reject_write("tap")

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
        """拒绝滑动，回放不允许改变设备状态。"""

        self._reject_write("swipe")

    def long_press(
        self,
        x: int,
        y: int,
        duration_ms: int,
        *,
        timeout_s: float = 5.0,
        parent_operation_id: str | None = None,
    ) -> None:
        """拒绝长按，回放不允许改变设备状态。"""

        self._reject_write("long_press")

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
        """拒绝文本输入，回放不允许改变设备状态。"""

        self._reject_write("input_text")

    def prepare_text_input(
        self,
        keyboard_package: str,
        *,
        timeout_s: float = 5.0,
        parent_operation_id: str | None = None,
    ) -> InputMethodSession:
        """拒绝切换输入法，回放不允许改变设备状态。"""

        self._reject_write("prepare_text_input")

    def restore_text_input(
        self,
        session: InputMethodSession,
        *,
        timeout_s: float = 5.0,
        parent_operation_id: str | None = None,
    ) -> None:
        """拒绝恢复输入法，回放不允许改变设备状态。"""

        self._reject_write("restore_text_input")

    def press_key(
        self, key: DeviceKey, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
    ) -> None:
        """拒绝按键输入，回放不允许改变设备状态。"""

        self._reject_write("press_key")
