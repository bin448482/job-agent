"""定义设备层 D0-D3 的公共数据类型、配置、协议和结构化错误。"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Protocol, TYPE_CHECKING

if TYPE_CHECKING:
    from .text_input import InputMethodSession


class DeviceState(str, Enum):
    """表示 ADB 设备绑定目标的当前连接状态。"""

    READY = "ready"
    OFFLINE = "offline"
    UNAUTHORIZED = "unauthorized"
    DISCONNECTED = "disconnected"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class DeviceInfo:
    """保存发现到的设备标识和 ADB 状态。"""

    serial: str
    state: DeviceState


@dataclass(frozen=True)
class ForegroundApp:
    """保存当前前台应用中可识别的包名与 Activity。"""

    package: str | None
    activity: str | None


@dataclass(frozen=True)
class ScreenSize:
    """保存当前方向下设备操作坐标空间的像素尺寸。"""

    width: int
    height: int


class DeviceKey(str, Enum):
    """表示设备层当前支持的基础按键。"""

    BACK = "BACK"
    HOME = "HOME"
    ENTER = "ENTER"


@dataclass(frozen=True)
class AdbConfig:
    """保存一次设备调用所使用的 ADB 可执行文件路径。"""

    adb_path: str = "adb"

    def __post_init__(self) -> None:
        """拒绝空路径，避免把无效配置传给子进程。"""

        if not isinstance(self.adb_path, str) or not self.adb_path.strip():
            raise ValueError("adb_path must be a non-empty string")


class Device(Protocol):
    """描述绑定设备的 D0-D3 公共调用签名；各阶段按计划逐步实现。"""

    def get_state(self, *, timeout_s: float = 5.0) -> DeviceState:
        """返回绑定设备的当前连接状态。"""

    def get_foreground_app(
        self, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
    ) -> ForegroundApp:
        """返回当前前台应用，并可关联调用方的业务操作。"""

    def get_screen_size(
        self, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
    ) -> ScreenSize:
        """返回当前方向下的操作坐标空间尺寸及父操作关联。"""

    def dump_ui(self, *, timeout_s: float = 5.0, parent_operation_id: str | None = None) -> str:
        """返回当前 UI 层级 XML 原文及父操作关联。"""

    def screenshot(self, *, timeout_s: float = 5.0, parent_operation_id: str | None = None) -> bytes:
        """返回当前屏幕 PNG 字节并关联调用方操作。"""

    def launch_app(
        self, package: str, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
    ) -> None:
        """请求启动应用并可关联调用方的业务操作。"""

    def tap(
        self, x: int, y: int, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
    ) -> None:
        """请求点击屏幕坐标并可关联调用方操作。"""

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
        """请求按指定路径和持续时间滑动。"""

    def long_press(
        self,
        x: int,
        y: int,
        duration_ms: int,
        *,
        timeout_s: float = 5.0,
        parent_operation_id: str | None = None,
    ) -> None:
        """请求在指定坐标按住指定时长并可关联调用方操作。"""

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
        """向当前焦点提交文本；ADB键盘等待连接，显式重试可清空，不聚焦或发送。"""

    def prepare_text_input(
        self,
        keyboard_package: str,
        *,
        timeout_s: float = 5.0,
        parent_operation_id: str | None = None,
    ) -> InputMethodSession:
        """临时选择指定输入法并返回恢复原状态所需的会话。"""

    def restore_text_input(
        self,
        session: InputMethodSession,
        *,
        timeout_s: float = 5.0,
        parent_operation_id: str | None = None,
    ) -> None:
        """恢复 prepare_text_input 记录的默认输入法状态。"""

    def press_key(
        self, key: DeviceKey, *, timeout_s: float = 5.0, parent_operation_id: str | None = None
    ) -> None:
        """请求发送基础按键并可关联调用方的业务操作。"""


class DeviceError(Exception):
    """提供设备操作失败的统一字段，便于调用方和日志定位。"""

    def __init__(
        self,
        *,
        operation: str,
        reason: str,
        trace_id: str | None = None,
        operation_id: str | None = None,
        log_path: str | None = None,
        effect_may_have_occurred: bool = False,
        message: str | None = None,
        trace_available: bool = True,
        trace_error: str | None = None,
    ) -> None:
        """初始化错误上下文；message 只应包含已脱敏的排障摘要。

        ``trace_available``/``trace_error`` 向后兼容：缺省为可用且无原因，由设备层
        在构造或上抛时按 ``TraceContext`` 填入，调用方可据此记录 trace 不可用。
        """

        self.operation = operation
        self.reason = reason
        self.trace_id = trace_id
        self.operation_id = operation_id
        self.log_path = log_path
        self.effect_may_have_occurred = effect_may_have_occurred
        self.trace_available = bool(trace_available)
        self.trace_error = trace_error
        super().__init__(message or f"{operation} failed: {reason}")


class DeviceUnavailableError(DeviceError):
    """表示设备操作时目标不可用、离线或未授权。"""


class DeviceTimeoutError(DeviceError):
    """表示主机等待 ADB 命令超过调用方给定的总时限。"""


class DeviceOperationError(DeviceError):
    """表示 ADB 不可用、命令失败或输出无法解析。"""
