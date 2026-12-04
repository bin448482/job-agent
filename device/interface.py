"""定义设备层 D0 的公共数据类型、配置、协议和结构化错误。"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Protocol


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
class AdbConfig:
    """保存一次设备调用所使用的 ADB 可执行文件路径。"""

    adb_path: str = "adb"

    def __post_init__(self) -> None:
        """拒绝空路径，避免把无效配置传给子进程。"""

        if not isinstance(self.adb_path, str) or not self.adb_path.strip():
            raise ValueError("adb_path must be a non-empty string")


class Device(Protocol):
    """描述 D0 设备绑定对象提供的只读状态查询能力。"""

    def get_state(self, *, timeout_s: float = 5.0) -> DeviceState:
        """返回绑定设备的当前连接状态。"""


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
    ) -> None:
        """初始化错误上下文；message 只应包含已脱敏的排障摘要。"""

        self.operation = operation
        self.reason = reason
        self.trace_id = trace_id
        self.operation_id = operation_id
        self.log_path = log_path
        self.effect_may_have_occurred = effect_may_have_occurred
        super().__init__(message or f"{operation} failed: {reason}")


class DeviceUnavailableError(DeviceError):
    """表示设备操作时目标不可用、离线或未授权。"""


class DeviceTimeoutError(DeviceError):
    """表示主机等待 ADB 命令超过调用方给定的总时限。"""


class DeviceOperationError(DeviceError):
    """表示 ADB 不可用、命令失败或输出无法解析。"""
