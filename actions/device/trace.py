"""提供 D0 设备调用使用的本机 JSONL 追踪上下文。"""

from __future__ import annotations

import json
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


_TRACE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


class TraceContext:
    """维护一次运行的 trace ID、日志文件和内存中的设备别名。"""

    def __init__(self, trace_id: str, log_path: Path | None) -> None:
        """创建已校验的追踪上下文；日志不可用时保留空路径和稳定原因码。"""

        self.trace_id = trace_id
        self._log_path = log_path
        self._device_aliases: dict[str, str] = {}
        self._next_operation = 0
        self._next_alias = 0
        self._error: str | None = None if log_path is not None else "trace_create_failed"

    @classmethod
    def create(
        cls, trace_id: str | None = None, *, log_dir: str | Path = "data/logs"
    ) -> "TraceContext":
        """创建上下文并尝试打开本次运行独立的 JSONL 日志文件。"""

        actual_trace_id = str(uuid.uuid4()) if trace_id is None else trace_id
        if not isinstance(actual_trace_id, str) or not _TRACE_ID_PATTERN.fullmatch(actual_trace_id):
            raise ValueError("trace_id must contain 1-128 ASCII letters, digits, '_' or '-'")

        try:
            directory = Path(log_dir)
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / f"device-{uuid.uuid4().hex}.jsonl"
            path.touch(exist_ok=False)
        except OSError as exc:
            print(f"device trace unavailable: {exc}", file=sys.stderr)
            path = None
        return cls(actual_trace_id, path)

    @property
    def log_path(self) -> str:
        """返回本次运行日志路径；日志不可用时返回空字符串。"""

        return str(self._log_path) if self._log_path is not None else ""

    @property
    def available(self) -> bool:
        """返回本次运行是否仍能写入 trace 日志；创建或首次写入失败后为 False。"""

        return self._log_path is not None and self._error is None

    @property
    def error(self) -> str | None:
        """返回稳定的 trace 不可用原因码；正常可用时为 None。"""

        return self._error

    def new_operation_id(self) -> str:
        """分配当前 trace 内唯一的公开操作 ID。"""

        self._next_operation += 1
        return f"op-{self._next_operation}"

    def device_alias(self, serial: str) -> str:
        """为设备序列号分配当前 trace 内稳定且不含序列号的别名。"""

        if serial not in self._device_aliases:
            self._next_alias += 1
            self._device_aliases[serial] = f"device-{self._next_alias}"
        return self._device_aliases[serial]

    def record(
        self,
        *,
        level: str = "INFO",
        operation_id: str,
        operation: str,
        event: str,
        parent_operation_id: str | None = None,
        related_operation_id: str | None = None,
        device_alias: str | None = None,
        parameters: dict[str, Any] | None = None,
        status: str | None = None,
        duration_ms: int | None = None,
        result_summary: dict[str, Any] | None = None,
        error_type: str | None = None,
        error_summary: str | None = None,
        exit_code: int | None = None,
    ) -> None:
        """追加一条脱敏 JSONL 事件；写入失败只报告而不改变业务结果。"""

        if self._log_path is None:
            return
        event_data: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": level,
            "trace_id": self.trace_id,
            "operation_id": operation_id,
            "parent_operation_id": parent_operation_id,
            "related_operation_id": related_operation_id,
            "device_alias": device_alias,
            "operation": operation,
            "event": event,
            "parameters": parameters or {},
            "status": status,
            "duration_ms": duration_ms,
            "result_summary": result_summary or {},
            "error_type": error_type,
            "error_summary": error_summary,
            "exit_code": exit_code,
        }
        try:
            with self._log_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(event_data, ensure_ascii=False) + "\n")
        except (OSError, TypeError, ValueError) as exc:
            if self._error is None:
                print(f"device trace write unavailable: {exc}", file=sys.stderr)
                self._error = "trace_write_failed"


def trace_unavailable_marker(source: object) -> dict[str, Any] | None:
    """把 trace 上下文或设备/动作错误的不可用状态整理为决策 JSON 的 device_trace 标记。

    ``source`` 可以是 ``TraceContext``（读 ``available``/``error``）或带有
    ``trace_available``/``trace_error`` 的结构化错误。可用时返回 None，调用方据此
    不写该键；不可用时返回稳定原因，不包含本机路径或异常正文。
    """

    available = getattr(source, "available", None)
    if available is None:
        available = getattr(source, "trace_available", True)
    if available is not False:
        return None
    error = getattr(source, "error", None) or getattr(source, "trace_error", None)
    return {"available": False, "error": str(error or "device_trace_unavailable")}
