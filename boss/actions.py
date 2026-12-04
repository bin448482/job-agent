"""提供绑定第一层设备接口的 BOSS 导航动作入口和统一 trace。"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from typing import TypeVar

from device.android_adb import AndroidAdbDevice
from device.interface import DeviceError

from . import navigation
from .types import BossActionError, JobsSource, NavigationTarget, PageState


_Result = TypeVar("_Result")


class BossActions:
    """以同一个设备绑定和 trace 提供 BOSS 页面导航。"""

    def __init__(self, device: AndroidAdbDevice) -> None:
        """绑定实现 D1/D2 方法及 trace 的设备 facade。"""

        self.device = device

    def _run_action(
        self,
        name: str,
        timeout_s: float,
        callback: Callable[[float, str], _Result],
        parameters: dict[str, str] | None = None,
    ) -> _Result:
        """为一次导航分配 operation ID、总预算与结果 trace。"""

        if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)):
            raise ValueError("timeout_s must be a positive number")
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("timeout_s must be a positive number")
        trace = self.device.trace
        operation_id = trace.new_operation_id()
        started_at = time.monotonic()
        deadline = started_at + timeout_s
        operation = f"boss.{name}"
        trace.record(
            operation_id=operation_id,
            operation=operation,
            event="start",
            device_alias=self.device.device_alias,
            parameters={"timeout_s": timeout_s, **(parameters or {})},
        )
        try:
            result = callback(deadline, operation_id)
        except BossActionError as error:
            error.trace_id = error.trace_id or trace.trace_id
            error.operation_id = error.operation_id or operation_id
            trace.record(
                level="ERROR",
                operation_id=operation_id,
                operation=operation,
                event="end",
                device_alias=self.device.device_alias,
                status="unknown" if error.effect_may_have_occurred else "failed",
                duration_ms=int((time.monotonic() - started_at) * 1000),
                result_summary={
                    "page_kind": error.page.kind.value if error.page is not None else None,
                    "effect_may_have_occurred": error.effect_may_have_occurred,
                },
                error_type=type(error).__name__,
                error_summary=error.reason,
            )
            raise
        except DeviceError as error:
            action_error = BossActionError(
                reason=error.reason,
                page=None,
                trace_id=trace.trace_id,
                operation_id=operation_id,
                effect_may_have_occurred=error.effect_may_have_occurred,
                device_operation_id=error.operation_id,
            )
            trace.record(
                level="ERROR",
                operation_id=operation_id,
                operation=operation,
                event="end",
                device_alias=self.device.device_alias,
                status="unknown" if error.effect_may_have_occurred else "failed",
                duration_ms=int((time.monotonic() - started_at) * 1000),
                result_summary={"effect_may_have_occurred": error.effect_may_have_occurred},
                error_type=type(action_error).__name__,
                error_summary=action_error.reason,
            )
            raise action_error from error
        except Exception as error:
            trace.record(
                level="ERROR",
                operation_id=operation_id,
                operation=operation,
                event="end",
                device_alias=self.device.device_alias,
                status="failed",
                duration_ms=int((time.monotonic() - started_at) * 1000),
                error_type=type(error).__name__,
                error_summary="action_failed",
            )
            raise
        page = result if isinstance(result, PageState) else None
        trace.record(
            operation_id=operation_id,
            operation=operation,
            event="end",
            device_alias=self.device.device_alias,
            status="ok",
            duration_ms=int((time.monotonic() - started_at) * 1000),
            result_summary={"page_kind": page.kind.value if page is not None else None},
        )
        return result

    def inspect_page(self, *, timeout_s: float) -> PageState:
        """读取当前前台和 UI，无法确认的页面保持 unknown。"""

        return self._run_action(
            "inspect_page",
            timeout_s,
            lambda deadline, operation_id: navigation.inspect_page(
                self, deadline=deadline, operation_id=operation_id
            ),
        )

    def enter_app(self, *, timeout_s: float) -> PageState:
        """必要时启动 BOSS 并返回重新读取的实际页面。"""

        return self._run_action(
            "enter_app",
            timeout_s,
            lambda deadline, operation_id: navigation.enter_app(
                self, deadline=deadline, operation_id=operation_id
            ),
        )

    def open_messages(self, *, timeout_s: float) -> PageState:
        """从已识别页面导航到消息列表并核验到达结果。"""

        return self._run_action(
            "open_messages",
            timeout_s,
            lambda deadline, operation_id: navigation.open_messages(
                self, deadline=deadline, operation_id=operation_id
            ),
        )

    def open_jobs(
        self, source: JobsSource | str, *, timeout_s: float
    ) -> PageState:
        """打开指定来源的职位列表，不把推荐来源冒称新职位。"""

        try:
            normalized_source = JobsSource(source)
        except (TypeError, ValueError) as error:
            raise ValueError("source must be a supported JobsSource") from error
        return self._run_action(
            "open_jobs",
            timeout_s,
            lambda deadline, operation_id: navigation.open_jobs(
                self, normalized_source, deadline=deadline, operation_id=operation_id
            ),
            parameters={"source": normalized_source.value},
        )

    def return_to(
        self, target: NavigationTarget | str, *, timeout_s: float
    ) -> PageState:
        """返回并验证当前已支持的职位或消息列表目标。"""

        try:
            normalized_target = NavigationTarget(target)
        except (TypeError, ValueError) as error:
            raise ValueError("target must be jobs or messages") from error
        return self._run_action(
            "return_to",
            timeout_s,
            lambda deadline, operation_id: navigation.return_to(
                self, normalized_target, deadline=deadline, operation_id=operation_id
            ),
            parameters={"target": normalized_target.value},
        )
