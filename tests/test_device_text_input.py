"""验证 D3 文本输入的参数边界、支持范围和派发后副作用语义。"""

from __future__ import annotations

import json
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from device import AndroidAdbDevice, DeviceOperationError, DeviceTimeoutError, TraceContext


def completed(returncode: int = 0) -> subprocess.CompletedProcess[str]:
    """构造共享 ADB transport 可读取的命令结果。"""

    return subprocess.CompletedProcess(["adb"], returncode, "", "")


class DeviceTextInputTests(unittest.TestCase):
    """验证 D3 只发送支持文本，且不会把用户字符解释为 shell 命令。"""

    def make_device(self) -> tuple[AndroidAdbDevice, tempfile.TemporaryDirectory[str]]:
        """创建使用临时 trace 文件的合成绑定设备。"""

        directory = tempfile.TemporaryDirectory()
        trace = TraceContext.create("text_test", log_dir=directory.name)
        return AndroidAdbDevice("selected", trace=trace), directory

    def test_ascii_text_is_one_quoted_argument_without_clear_or_send(self) -> None:
        """空格、引号及 shell 符号应作为单个文本参数传递且不附加其他动作。"""

        device, directory = self.make_device()
        self.addCleanup(directory.cleanup)
        text = "Hi 'there' \"50% & $(echo unsafe); done"
        encoded = text.replace(" ", "%s")

        with patch("device.android_adb.subprocess.run", return_value=completed()) as run:
            device.input_text(text)

        argv = run.call_args.args[0]
        self.assertEqual(argv[1:], ["-s", "selected", "shell", "input", "text", shlex.quote(encoded)])
        self.assertFalse(run.call_args.kwargs["shell"])
        self.assertEqual(shlex.split(argv[-1]), [encoded])
        run.assert_called_once()

    def test_unsupported_text_fails_before_dispatch_without_logging_body(self) -> None:
        """中文、控制字符、表情和保留的百分号序列应在调用 ADB 前报 unsupported。"""

        cases = ("中文机密", "line\nbreak", "tab\ttext", "emoji 😀", "%s")
        device, directory = self.make_device()
        self.addCleanup(directory.cleanup)

        with patch("device.android_adb.subprocess.run") as run:
            for text in cases:
                with self.subTest(text=text), self.assertRaises(DeviceOperationError) as raised:
                    device.input_text(text)
                self.assertEqual(raised.exception.reason, "unsupported")
                self.assertFalse(raised.exception.effect_may_have_occurred)

        run.assert_not_called()
        log = Path(device.trace.log_path).read_text(encoding="utf-8")
        self.assertNotIn("中文机密", log)
        self.assertTrue(all(json.loads(line)["operation"] == "input_text" for line in log.splitlines()))

    def test_dispatched_timeout_marks_input_effect_as_uncertain(self) -> None:
        """ADB 命令派发后超时应说明文本可能已经部分或全部写入。"""

        device, directory = self.make_device()
        self.addCleanup(directory.cleanup)
        with patch(
            "device.android_adb.subprocess.run",
            side_effect=subprocess.TimeoutExpired(["adb"], 0.01),
        ) as run:
            with self.assertRaises(DeviceTimeoutError) as raised:
                device.input_text("test")

        run.assert_called_once()
        self.assertEqual(raised.exception.operation, "input_text")
        self.assertTrue(raised.exception.effect_may_have_occurred)

    def test_empty_text_is_a_noop_and_invalid_arguments_are_not_dispatched(self) -> None:
        """空文本不派发动作，非法文本类型或超时在派发前拒绝。"""

        device, directory = self.make_device()
        self.addCleanup(directory.cleanup)
        with patch("device.android_adb.subprocess.run") as run:
            device.input_text("")
            with self.assertRaises(ValueError):
                device.input_text(123)  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                device.input_text("test", timeout_s=0)

        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
