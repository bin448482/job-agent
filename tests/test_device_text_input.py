"""验证 D3 文本输入的参数边界、支持范围和派发后副作用语义。"""

from __future__ import annotations

import base64
import json
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from device import AndroidAdbDevice, DeviceOperationError, DeviceTimeoutError, TraceContext


def completed(
    returncode: int = 0, stdout: str = "", stderr: str = "",
) -> subprocess.CompletedProcess[str]:
    """构造共享 ADB transport 可读取的命令结果。"""

    return subprocess.CompletedProcess(["adb"], returncode, stdout, stderr)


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

        cases = (("中文机密", "adb_input"), ("line\nbreak", "adb_input"), ("tab\ttext", "adb_input"), ("emoji 😀", "adb_input"), ("%s", "adb_input"), ("\0", "adb_keyboard"), ("\ud800", "adb_keyboard"), ("\x1b", "adb_keyboard"))
        device, directory = self.make_device()
        self.addCleanup(directory.cleanup)

        with patch("device.android_adb.subprocess.run") as run:
            for text, method in cases:
                with self.subTest(text=text), self.assertRaises(DeviceOperationError) as raised:
                    device.input_text(text, method=method)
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
        for method in ("adb_input", "adb_keyboard"):
            with self.subTest(method=method), patch('device.text_input._wait_input_connection'), patch(
                "device.android_adb.subprocess.run",
                side_effect=subprocess.TimeoutExpired(["adb"], 0.01),
            ) as run:
                with self.assertRaises(DeviceTimeoutError) as raised:
                    device.input_text("test", method=method)
            run.assert_called_once()
            error = raised.exception
            self.assertEqual(error.operation, "input_text")
            self.assertTrue(error.effect_may_have_occurred)
            events = [json.loads(line) for line in Path(device.trace.log_path).read_text().splitlines()]
            public = [e for e in events if e["operation_id"] == error.operation_id]
            self.assertEqual(public[-1]["status"], "timeout")
            self.assertTrue(any(e.get("parent_operation_id") == error.operation_id for e in events))

    def test_unicode_base64_is_exact_scoped_and_private(self) -> None:
        """UTF-8 载荷精确保留字符，固定目标包，且 trace 不保存正文。"""

        device, directory = self.make_device()
        self.addCleanup(directory.cleanup)
        for text in ("中文 English 123 ，。！？'\"%s&$(x)", "行一\n行二\t😀", "中" * 1000):
            with self.subTest(length=len(text)), patch('device.text_input._wait_input_connection'), patch("device.android_adb.subprocess.run", return_value=completed()) as run:
                device.input_text(text, method="adb_keyboard")
            argv = run.call_args.args[0]
            self.assertEqual(argv[1:-1], ["-s", "selected", "shell", "am", "broadcast", "-p", "com.android.adbkeyboard", "-a", "ADB_INPUT_B64", "--es", "msg"])
            self.assertEqual(base64.b64decode(argv[-1]).decode("utf-8"), text)
            self.assertNotIn(text, Path(device.trace.log_path).read_text(encoding="utf-8"))
            run.assert_called_once()

    def test_broadcast_reported_failure_keeps_public_trace_and_uncertain_effect(self) -> None:
        """广播进程退出零但明确报告错误时，不能记为成功或可安全重试。"""

        device, directory = self.make_device()
        self.addCleanup(directory.cleanup)
        response = subprocess.CompletedProcess(["adb"], 0, "Error: receiver failed", "")
        with patch('device.text_input._wait_input_connection'), patch("device.android_adb.subprocess.run", return_value=response):
            with self.assertRaises(DeviceOperationError) as raised:
                device.input_text("中文", method="adb_keyboard")
        error = raised.exception
        self.assertTrue(error.effect_may_have_occurred)
        self.assertEqual(error.reason, "command_failed")
        events = [json.loads(line) for line in Path(device.trace.log_path).read_text().splitlines()]
        self.assertEqual(events[-1]["operation_id"], error.operation_id)
        self.assertEqual(events[-1]["status"], "failed")
        self.assertTrue(any(e.get("parent_operation_id") == error.operation_id for e in events))

    def test_empty_text_is_a_noop_and_invalid_arguments_are_not_dispatched(self) -> None:
        """空文本不派发动作，非法文本类型或超时在派发前拒绝。"""

        device, directory = self.make_device()
        self.addCleanup(directory.cleanup)
        with patch("device.android_adb.subprocess.run") as run:
            device.input_text("")
            with self.assertRaises(ValueError):
                device.input_text("test", method="unknown")
            with self.assertRaises(ValueError):
                device.input_text(123)  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                device.input_text("test", timeout_s=0)

        run.assert_not_called()

    def test_keyboard_waits_for_editor_connection_before_broadcast(self) -> None:
        """连接延迟时先轮询，确认IME与EditText后才广播且不输出正文。"""
        device, directory = self.make_device()
        self.addCleanup(directory.cleanup)
        calls = []
        def run_command(operation, args, **kwargs):
            """模拟先无连接、后已服务EditText，记录实际命令顺序。"""
            calls.append(args)
            if args[-2:] == ['dumpsys', 'input_method']:
                return ('mCurMethodId=other/.IME' if len(calls) == 1 else
                        'mCurMethodId=com.android.adbkeyboard/.AdbIME\nmServedView=android.widget.EditText{view}')
            return 'Broadcast completed: result=0'
        with patch.object(device, '_run_device_command', side_effect=run_command):
            device.input_text('合成文字', method='adb_keyboard')
        self.assertGreaterEqual(len(calls), 4)
        self.assertTrue(all(args[-2:] == ['dumpsys','input_method'] for args in calls[:-1]))
        self.assertIn('ADB_INPUT_B64', calls[-1])

    def test_unready_editor_never_broadcasts_and_retry_clear_is_explicit(self) -> None:
        """未就绪到期无广播；明确重试才清空并提交，保持有限总预算。"""
        device, directory = self.make_device()
        self.addCleanup(directory.cleanup)
        with patch.object(device, '_run_device_command', return_value='mCurMethodId=other/.IME') as run:
            with self.assertRaises(DeviceOperationError) as caught:
                device.input_text('合成文字', method='adb_keyboard', timeout_s=0.05)
            self.assertEqual(caught.exception.reason, 'input_connection_unconfirmed')
            self.assertFalse(caught.exception.effect_may_have_occurred)
            self.assertTrue(all(call.args[1][-2:] == ['dumpsys','input_method'] for call in run.call_args_list))
        with patch('device.text_input._wait_input_connection'), patch('device.android_adb.subprocess.run', return_value=completed()) as run:
            device.input_text('合成文字', method='adb_keyboard', replace_existing=True)
        self.assertEqual(len(run.call_args_list), 2)
        self.assertIn('ADB_CLEAR_TEXT', run.call_args_list[0].args[0])
        self.assertIn('ADB_INPUT_B64', run.call_args_list[1].args[0])

    def test_temporary_keyboard_session_restores_previous_input_method(self) -> None:
        """发送前选择已安装键盘，发送后恢复原默认项并撤销临时启用。"""

        device, directory = self.make_device()
        self.addCleanup(directory.cleanup)
        previous = "example.ime/.Keyboard"
        selected = "com.android.adbkeyboard/.AdbIME"
        responses = [
            completed(stdout=previous),
            completed(stdout=selected + "\n"),
            completed(stdout="example.ime/.Keyboard\n"),
            completed(),
            completed(),
            completed(stdout=selected),
            completed(),
            completed(stdout=previous),
            completed(),
        ]
        with patch("device.android_adb.subprocess.run", side_effect=responses) as run:
            session = device.prepare_text_input("com.android.adbkeyboard", timeout_s=5)
            device.restore_text_input(session, timeout_s=5)

        self.assertEqual(session.previous_ime, previous)
        self.assertEqual(session.selected_ime, selected)
        self.assertTrue(session.enabled_here)
        self.assertTrue(session.changed_here)
        commands = [call.args[0][-5:] for call in run.call_args_list]
        self.assertEqual(len(commands), 9)
        self.assertEqual(commands[4][-4:], ["shell", "ime", "set", selected])
        self.assertEqual(commands[6][-4:], ["shell", "ime", "set", previous])
        self.assertEqual(commands[8][-4:], ["shell", "ime", "disable", selected])


if __name__ == "__main__":
    unittest.main()
