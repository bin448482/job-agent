"""验证 D0 设备契约及共享 ADB transport 的绑定、输出和错误语义。"""

from __future__ import annotations

import json
import math
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from actions.device import (
    AdbConfig,
    Adjustment,
    AndroidAdbDevice,
    DeviceOperationError,
    DeviceState,
    DeviceTimeoutError,
    TraceContext,
    diagnose,
    apply_adjustment,
    list_devices,
    verify,
)


def completed(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    """构造与 subprocess.run 兼容的文本结果。"""

    return subprocess.CompletedProcess(["adb"], returncode, stdout, stderr)


class DeviceD0Tests(unittest.TestCase):
    """覆盖 D0 状态映射及共用 transport 的选择、错误和日志边界。"""

    def trace(self) -> tuple[TraceContext, tempfile.TemporaryDirectory[str]]:
        """创建临时日志上下文，避免测试写入项目 data。"""

        directory = tempfile.TemporaryDirectory()
        return TraceContext.create("trace_test", log_dir=directory.name), directory

    def test_parse_state_mapping_and_unknown(self) -> None:
        """应映射 ready/offline/unauthorized 并保留未知状态。"""

        trace, directory = self.trace()
        self.addCleanup(directory.cleanup)
        with patch("actions.device.android_adb.subprocess.run", return_value=completed("List of devices attached\nA\tdevice\nB\toffline\nC\tunauthorized\nD\tbootloader\n")):
            devices = list_devices(config=AdbConfig("C:\\Android SDK\\adb.exe"), trace=trace)
        self.assertEqual([device.state for device in devices], [DeviceState.READY, DeviceState.OFFLINE, DeviceState.UNAUTHORIZED, DeviceState.UNKNOWN])

    def test_explicit_binding_does_not_switch_target(self) -> None:
        """绑定 serial 缺失时应断开，即使其他设备处于 ready。"""

        trace, directory = self.trace()
        self.addCleanup(directory.cleanup)
        with patch("actions.device.android_adb.subprocess.run", return_value=completed("List of devices attached\nother\tdevice\n")):
            device = AndroidAdbDevice("selected", trace=trace)
            self.assertEqual(device.get_state(), DeviceState.DISCONNECTED)

    def test_adb_path_and_timeout_are_forwarded(self) -> None:
        """ADB 路径、参数数组和超时应显式传给主机子进程。"""

        trace, directory = self.trace()
        self.addCleanup(directory.cleanup)
        with patch("actions.device.android_adb.subprocess.run", return_value=completed("List of devices attached\n")) as run:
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
        with patch("actions.device.android_adb.subprocess.run", side_effect=FileNotFoundError):
            with self.assertRaises(DeviceOperationError) as raised:
                list_devices(trace=trace)
        self.assertEqual(raised.exception.reason, "adb_unavailable")
        self.assertEqual(raised.exception.trace_id, "trace_test")

        with patch("actions.device.android_adb.subprocess.run", side_effect=subprocess.TimeoutExpired(["adb"], 1)):
            with self.assertRaises(DeviceTimeoutError):
                list_devices(trace=trace)

        with patch("actions.device.android_adb.subprocess.run", return_value=completed("broken\n")):
            with self.assertRaises(DeviceOperationError) as raised:
                list_devices(trace=trace)
        self.assertEqual(raised.exception.reason, "invalid_output")

    def test_trace_has_parent_link_and_no_serial_or_text(self) -> None:
        """日志应关联接口与内部命令，并避免记录 serial 或输入正文。"""

        trace, directory = self.trace()
        self.addCleanup(directory.cleanup)
        serial = "SERIAL-SECRET"
        with patch("actions.device.android_adb.subprocess.run", return_value=completed(f"List of devices attached\n{serial}\tdevice\n")):
            AndroidAdbDevice(serial, trace=trace).get_state()
        with patch("actions.device.android_adb.subprocess.run", return_value=completed(stderr=f"failed for {serial}", returncode=1)):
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
        with patch("actions.device.android_adb.subprocess.run", side_effect=responses) as run:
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

    def test_adjustment_returns_local_config_without_running_or_overwriting(self) -> None:
        """路径调整只返回新配置；失败保持旧配置并记录关联，绝不执行候选文件。"""

        trace, directory = self.trace()
        self.addCleanup(directory.cleanup)
        candidate = Path(directory.name) / "adb.exe"
        candidate.write_bytes(b"test executable placeholder")
        old = AdbConfig("old-adb")
        device = AndroidAdbDevice("selected", config=old, trace=trace)
        with patch("actions.device.android_adb.subprocess.run") as run, patch("actions.device.doctor.os.access", return_value=True):
            result = apply_adjustment(Adjustment("set_adb_path", str(candidate)), config=old,
                                      trace=trace, failed_operation_id="failed-1")
            self.assertEqual(result.status, "applied")
            self.assertTrue(result.changed)
            self.assertEqual(result.config.adb_path, str(candidate.resolve()))
            self.assertIs(device.config, old)
            for adjustment, expected in (
                (Adjustment("set_adb_path", ""), "failed"),
                (Adjustment("set_adb_path", str(candidate.parent / "missing")), "failed"),
                (Adjustment("set_adb_path", str(candidate.parent)), "failed"),
                (Adjustment("unknown", str(candidate)), "needs_user_action"),
            ):
                with self.subTest(adjustment=adjustment):
                    failure = apply_adjustment(adjustment, config=old, trace=trace)
                    self.assertEqual(failure.status, expected)
                    self.assertIs(failure.config, old)
                    self.assertFalse(failure.changed)
            run.assert_not_called()
        records = [json.loads(line) for line in Path(trace.log_path).read_text(encoding="utf-8").splitlines()]
        self.assertTrue(any(r["related_operation_id"] == "failed-1" for r in records))

    def test_verify_checks_results_and_never_replays_actions(self) -> None:
        """复验区分断开与成功，动作仅未验证，失败和输入正文不泄露。"""

        trace, directory = self.trace()
        self.addCleanup(directory.cleanup)
        device = Mock(trace=trace)
        for state, expected in ((DeviceState.READY, "passed"), (DeviceState.DISCONNECTED, "failed")):
            with self.subTest(state=state):
                device.get_state.return_value = state
                self.assertEqual(verify(device, "get_state").status, expected)
        device.screenshot.side_effect = DeviceOperationError(operation="screenshot", reason="invalid_output", operation_id="failed-read")
        self.assertEqual(verify(device, "screenshot").status, "failed")
        for name in ("launch_app", "tap", "swipe", "press_key", "input_text"):
            with self.subTest(operation=name):
                self.assertEqual(verify(device, name).status, "unverified")
                getattr(device, name).assert_not_called()
        with self.assertRaises(ValueError):
            verify(device, "shell arbitrary")
        records = [json.loads(line) for line in Path(trace.log_path).read_text(encoding="utf-8").splitlines()]
        self.assertTrue(any(r["related_operation_id"] == "failed-read" for r in records))

    def test_shared_transport_binds_target_and_preserves_binary_output(self) -> None:
        """共享传输应固定 serial、按需返回 bytes 并记录父子 trace。"""

        trace, directory = self.trace()
        self.addCleanup(directory.cleanup)
        output = b"\x89PNG\r\n\x1a\n"
        with patch(
            "actions.device.android_adb.subprocess.run",
            return_value=subprocess.CompletedProcess(["adb"], 0, output, b""),
        ) as run:
            device = AndroidAdbDevice("selected", config=AdbConfig("adb-custom"), trace=trace)
            result = device._run_device_command(
                "screenshot", ["exec-out", "screencap", "-p"], timeout_s=2.0, output="bytes"
            )

        self.assertEqual(result, output)
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["adb-custom", "-s", "selected", "exec-out", "screencap", "-p"])
        self.assertFalse(kwargs["text"])
        records = [json.loads(line) for line in Path(trace.log_path).read_text(encoding="utf-8").splitlines()]
        parent = next(record for record in records if record["operation"] == "screenshot" and record["event"] == "start")
        self.assertTrue(any(record["parent_operation_id"] == parent["operation_id"] for record in records if record["operation"] == "adb_command"))

    def test_shared_transport_returns_text_for_text_output(self) -> None:
        """文本 transport 以 str 返回 stdout，并启用 subprocess 文本解码。"""

        trace, directory = self.trace()
        self.addCleanup(directory.cleanup)
        with patch("actions.device.android_adb.subprocess.run", return_value=completed("screen size: 1080x2400\n")) as run:
            device = AndroidAdbDevice("selected", trace=trace)
            result = device._run_device_command("get_screen_size", ["shell", "wm", "size"], timeout_s=2.0)

        self.assertEqual(result, "screen size: 1080x2400\n")
        self.assertIsInstance(result, str)
        self.assertTrue(run.call_args.kwargs["text"])

    def test_shared_transport_marks_dispatched_side_effect_timeout_uncertain(self) -> None:
        """派发后的副作用超时应标记可能已发生，且错误保留调用上下文。"""

        trace, directory = self.trace()
        self.addCleanup(directory.cleanup)
        with patch(
            "actions.device.android_adb.subprocess.run",
            side_effect=subprocess.TimeoutExpired(["adb"], 0.01),
        ) as run:
            device = AndroidAdbDevice("selected", trace=trace)
            with self.assertRaises(DeviceTimeoutError) as raised:
                device._run_device_command(
                    "tap", ["shell", "input", "tap", "1", "2"], timeout_s=0.01, may_have_side_effects=True
                )

        self.assertEqual(raised.exception.operation, "tap")
        self.assertTrue(raised.exception.effect_may_have_occurred)
        run.assert_called_once()
        records = [json.loads(line) for line in Path(trace.log_path).read_text(encoding="utf-8").splitlines()]
        operation_end = next(
            record for record in records if record["operation"] == "tap" and record["event"] == "end"
        )
        self.assertTrue(operation_end["result_summary"]["effect_may_have_occurred"])

    def test_shared_transport_marks_nonzero_side_effect_command_uncertain(self) -> None:
        """副作用命令已派发但返回非零时也保留效果不确定标记。"""

        trace, directory = self.trace()
        self.addCleanup(directory.cleanup)
        with patch(
            "actions.device.android_adb.subprocess.run",
            return_value=completed(stderr="failed", returncode=1),
        ):
            device = AndroidAdbDevice("selected", trace=trace)
            with self.assertRaises(DeviceOperationError) as raised:
                device._run_device_command(
                    "input_text", ["shell", "input", "text", "hello"], timeout_s=1.0, may_have_side_effects=True
                )

        self.assertEqual(raised.exception.reason, "command_failed")
        self.assertTrue(raised.exception.effect_may_have_occurred)

    def test_shared_transport_does_not_dispatch_after_total_budget_expires(self) -> None:
        """共享起点的总预算耗尽后不再派发命令，副作用标记保持 false。"""

        trace, directory = self.trace()
        self.addCleanup(directory.cleanup)
        device = AndroidAdbDevice("selected", trace=trace)
        with (
            patch("actions.device.android_adb.time.monotonic", return_value=11.0),
            patch("actions.device.android_adb.subprocess.run") as run,
        ):
            with self.assertRaises(DeviceTimeoutError) as raised:
                device._run_device_command(
                    "tap",
                    ["shell", "input", "tap", "1", "2"],
                    timeout_s=1.0,
                    started_at=10.0,
                    may_have_side_effects=True,
                )

        run.assert_not_called()
        self.assertFalse(raised.exception.effect_may_have_occurred)

    def test_shared_transport_does_not_dispatch_when_action_cannot_fit_budget(self) -> None:
        """动作所需最低运行时间超过剩余总预算时应在派发前失败。"""

        trace, directory = self.trace()
        self.addCleanup(directory.cleanup)
        device = AndroidAdbDevice("selected", trace=trace)
        with (
            patch("actions.device.android_adb.time.monotonic", return_value=10.0),
            patch("actions.device.android_adb.subprocess.run") as run,
        ):
            with self.assertRaises(DeviceTimeoutError) as raised:
                device._run_device_command(
                    "swipe",
                    ["shell", "input", "swipe", "1", "2", "3", "4", "1000"],
                    timeout_s=0.5,
                    started_at=10.0,
                    minimum_runtime_s=1.0,
                    may_have_side_effects=True,
                )

        run.assert_not_called()
        self.assertFalse(raised.exception.effect_may_have_occurred)


if __name__ == "__main__":
    unittest.main()
