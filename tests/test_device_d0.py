"""验证 D0 设备发现、绑定、错误、trace 和 doctor 的可观察契约。"""

from __future__ import annotations

import json
import math
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from device import (
    AdbConfig,
    AndroidAdbDevice,
    DeviceOperationError,
    DeviceState,
    DeviceTimeoutError,
    TraceContext,
    diagnose,
    list_devices,
)


def completed(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    """构造与 subprocess.run 兼容的文本结果。"""

    return subprocess.CompletedProcess(["adb"], returncode, stdout, stderr)


class DeviceD0Tests(unittest.TestCase):
    """覆盖 D0 的状态映射、选择、错误和日志边界。"""

    def trace(self) -> tuple[TraceContext, tempfile.TemporaryDirectory[str]]:
        """创建临时日志上下文，避免测试写入项目 data。"""

        directory = tempfile.TemporaryDirectory()
        return TraceContext.create("trace_test", log_dir=directory.name), directory

    def test_parse_state_mapping_and_unknown(self) -> None:
        """应映射 ready/offline/unauthorized 并保留未知状态。"""

        trace, directory = self.trace()
        self.addCleanup(directory.cleanup)
        with patch("device.android_adb.subprocess.run", return_value=completed("List of devices attached\nA\tdevice\nB\toffline\nC\tunauthorized\nD\tbootloader\n")):
            devices = list_devices(config=AdbConfig("C:\\Android SDK\\adb.exe"), trace=trace)
        self.assertEqual([device.state for device in devices], [DeviceState.READY, DeviceState.OFFLINE, DeviceState.UNAUTHORIZED, DeviceState.UNKNOWN])

    def test_explicit_binding_does_not_switch_target(self) -> None:
        """绑定 serial 缺失时应断开，即使其他设备处于 ready。"""

        trace, directory = self.trace()
        self.addCleanup(directory.cleanup)
        with patch("device.android_adb.subprocess.run", return_value=completed("List of devices attached\nother\tdevice\n")):
            device = AndroidAdbDevice("selected", trace=trace)
            self.assertEqual(device.get_state(), DeviceState.DISCONNECTED)

    def test_adb_path_and_timeout_are_forwarded(self) -> None:
        """ADB 路径、参数数组和超时应显式传给主机子进程。"""

        trace, directory = self.trace()
        self.addCleanup(directory.cleanup)
        with patch("device.android_adb.subprocess.run", return_value=completed("List of devices attached\n")) as run:
            list_devices(config=AdbConfig("C:\\SDK Folder\\adb.exe"), trace=trace, timeout_s=2.5)
        run.assert_called_once()
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["C:\\SDK Folder\\adb.exe", "devices", "-l"])
        self.assertFalse(kwargs["shell"])
        self.assertEqual(kwargs["timeout"], 2.5)

    def test_errors_include_context_and_map_failures(self) -> None:
        """不可执行、超时和损坏输出应映射为结构化错误。"""

        trace, directory = self.trace()
        self.addCleanup(directory.cleanup)
        with patch("device.android_adb.subprocess.run", side_effect=FileNotFoundError):
            with self.assertRaises(DeviceOperationError) as raised:
                list_devices(trace=trace)
        self.assertEqual(raised.exception.reason, "adb_unavailable")
        self.assertEqual(raised.exception.trace_id, "trace_test")

        with patch("device.android_adb.subprocess.run", side_effect=subprocess.TimeoutExpired(["adb"], 1)):
            with self.assertRaises(DeviceTimeoutError):
                list_devices(trace=trace)

        with patch("device.android_adb.subprocess.run", return_value=completed("broken\n")):
            with self.assertRaises(DeviceOperationError) as raised:
                list_devices(trace=trace)
        self.assertEqual(raised.exception.reason, "invalid_output")

    def test_trace_has_parent_link_and_no_serial_or_text(self) -> None:
        """日志应关联接口与内部命令，并避免记录 serial 或输入正文。"""

        trace, directory = self.trace()
        self.addCleanup(directory.cleanup)
        serial = "SERIAL-SECRET"
        with patch("device.android_adb.subprocess.run", return_value=completed(f"List of devices attached\n{serial}\tdevice\n")):
            AndroidAdbDevice(serial, trace=trace).get_state()
        with patch("device.android_adb.subprocess.run", return_value=completed(stderr=f"failed for {serial}", returncode=1)):
            with self.assertRaises(DeviceOperationError) as raised:
                list_devices(trace=trace)
        self.assertNotIn(serial, str(raised.exception))
        lines = Path(trace.log_path).read_text(encoding="utf-8").splitlines()
        records = [json.loads(line) for line in lines]
        self.assertTrue(any(record["parent_operation_id"] for record in records if record["operation"] == "adb_command"))
        self.assertTrue(any(record["exit_code"] == 1 for record in records))
        payload = Path(trace.log_path).read_text(encoding="utf-8")
        self.assertNotIn(serial, payload)
        self.assertNotIn("secret-input", payload)

    def test_diagnose_is_read_only_and_related(self) -> None:
        """doctor 应查询版本和清单，并保留失败操作关联 ID。"""

        trace, directory = self.trace()
        self.addCleanup(directory.cleanup)
        responses = [completed("Android Debug Bridge version 1.0.41\n"), completed("List of devices attached\n")]
        with patch("device.android_adb.subprocess.run", side_effect=responses) as run:
            report = diagnose(config=AdbConfig(), trace=trace, failed_operation_id="op-failed")
        self.assertEqual(report.related_operation_id, "op-failed")
        self.assertEqual([call.args[0][1] for call in run.call_args_list], ["version", "devices"])
        self.assertEqual([check.status for check in report.checks], ["ok", "ok"])

    def test_invalid_trace_and_timeout_are_rejected(self) -> None:
        """trace ID 和超时校验应在发出设备操作前失败。"""

        with self.assertRaises(ValueError):
            TraceContext.create("bad trace")
        with self.assertRaises(ValueError):
            TraceContext.create("")
        with self.assertRaises(ValueError):
            AndroidAdbDevice("serial").get_state(timeout_s=True)
        with self.assertRaises(ValueError):
            AndroidAdbDevice("serial").get_state(timeout_s=math.nan)


if __name__ == "__main__":
    unittest.main()
