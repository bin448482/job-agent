"""验证 D2 设备动作的参数边界、ADB 参数和失败语义。"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from actions.device import AdbConfig, AndroidAdbDevice, DeviceKey, DeviceOperationError, TraceContext
from actions.device.actions import launch_app, press_key, swipe, tap


class DeviceActionsTests(unittest.TestCase):
    """覆盖 D2 四个动作的参数数组和副作用合同。"""

    def setUp(self) -> None:
        """创建返回成功文本的绑定设备替身。"""

        self.device = Mock()
        self.device._run_device_command.return_value = "Events injected: 1\n"
        self.trace_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.trace_directory.cleanup)
        self.trace = TraceContext.create("actions_test", log_dir=self.trace_directory.name)
        self.device.trace = self.trace
        self.device.device_alias = "device-test"

    def test_tap_forwards_coordinates_and_side_effect_contract(self) -> None:
        """点击应使用参数数组、总超时和副作用标记。"""

        tap(self.device, 12, 34, timeout_s=2.5)
        self.device._run_device_command.assert_called_once()
        args, kwargs = self.device._run_device_command.call_args
        self.assertEqual(args, ("tap", ["shell", "input", "tap", "12", "34"]))
        self.assertEqual(kwargs["timeout_s"], 2.5)
        self.assertIsInstance(kwargs["started_at"], float)
        self.assertEqual(kwargs["output"], "text")
        self.assertTrue(kwargs["may_have_side_effects"])

    def test_swipe_and_press_key_use_expected_adb_arguments(self) -> None:
        """滑动和按键应保持坐标、持续时间及既定按键名。"""

        swipe(self.device, 1, 2, 30, 40, 500)
        self.assertEqual(
            self.device._run_device_command.call_args.args,
            ("swipe", ["shell", "input", "swipe", "1", "2", "30", "40", "500"]),
        )
        self.assertEqual(self.device._run_device_command.call_args.kwargs["minimum_runtime_s"], 0.5)
        self.device._run_device_command.reset_mock()
        press_key(self.device, DeviceKey.BACK)
        self.assertEqual(
            self.device._run_device_command.call_args.args,
            ("press_key", ["shell", "input", "keyevent", "BACK"]),
        )

    def test_launch_uses_one_package_argument_and_rejects_explicit_failure(self) -> None:
        """启动应隔离包名参数，并把 monkey 明确失败报告为结构化错误。"""

        launch_app(self.device, "com.example.app")
        args = self.device._run_device_command.call_args.args
        self.assertEqual(
            args,
            (
                "launch_app",
                [
                    "shell",
                    "monkey",
                    "-p",
                    "com.example.app",
                    "-c",
                    "android.intent.category.LAUNCHER",
                    "1",
                ],
            ),
        )
        self.device._run_device_command.reset_mock()
        self.device._run_device_command.return_value = "No activities found to run, monkey aborted.\n"
        with self.assertRaises(DeviceOperationError) as raised:
            launch_app(self.device, "com.example.missing")
        self.assertEqual(raised.exception.reason, "target_missing")
        self.assertTrue(raised.exception.effect_may_have_occurred)
        self.assertEqual(raised.exception.operation, "launch_app")
        self.assertIsNotNone(raised.exception.operation_id)

        actual_trace = TraceContext.create("launch_trace", log_dir=self.trace_directory.name)
        actual_device = AndroidAdbDevice("selected", config=AdbConfig("adb-custom"), trace=actual_trace)
        with patch(
            "actions.device.android_adb.subprocess.run",
            return_value=subprocess.CompletedProcess(
                ["adb"], 0, "No activities found to run, monkey aborted.\n", ""
            ),
        ) as run:
            with self.assertRaises(DeviceOperationError) as integrated_error:
                actual_device.launch_app("com.example.missing")

        self.assertTrue(integrated_error.exception.effect_may_have_occurred)
        self.assertIsNotNone(integrated_error.exception.operation_id)
        records = [
            json.loads(line)
            for line in Path(actual_trace.log_path).read_text(encoding="utf-8").splitlines()
        ]
        public_events = [
            record for record in records
            if record["operation_id"] == integrated_error.exception.operation_id
        ]
        self.assertEqual([record["event"] for record in public_events], ["start", "end"])
        self.assertEqual(public_events[-1]["status"], "failed")
        self.assertTrue(public_events[-1]["result_summary"]["effect_may_have_occurred"])
        helper_ids = {
            record["operation_id"] for record in records
            if record["operation"] == "launch_app"
            and record["parent_operation_id"] == integrated_error.exception.operation_id
            and record["event"] == "start"
        }
        adb_result = next(
            record for record in records
            if record["operation"] == "adb_command"
            and record["parent_operation_id"] in helper_ids
            and record["event"] == "end"
        )
        self.assertEqual(adb_result["status"], "ok")
        self.assertNotIn(
            "No activities found",
            Path(actual_trace.log_path).read_text(encoding="utf-8"),
        )
        self.assertNotIn("No activities found", str(integrated_error.exception))
        self.assertEqual(run.call_count, 1)

    def test_invalid_inputs_are_rejected_before_dispatch(self) -> None:
        """bool、负数、零持续时间、非法包名和未定义按键不得触发设备命令。"""

        invalid_calls = (
            lambda: tap(self.device, True, 1),
            lambda: tap(self.device, 1, -1),
            lambda: swipe(self.device, 1, 2, 3, 4, 0),
            lambda: swipe(self.device, 1, 2, 3, 4, True),
            lambda: press_key(self.device, "BACK"),
            lambda: launch_app(self.device, "com.example.app;echo hacked"),
            lambda: launch_app(self.device, "com.example.app", timeout_s=True),
        )
        for call in invalid_calls:
            with self.assertRaises(ValueError):
                call()
        self.device._run_device_command.assert_not_called()


if __name__ == "__main__":
    unittest.main()
