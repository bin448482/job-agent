"""验证 D1 读取接口的 ADB 输出解析、清理和二进制边界。"""

from __future__ import annotations

import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from actions.device import AdbConfig, AndroidAdbDevice, DeviceOperationError, TraceContext


def completed_text(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    """构造共享文本 ADB transport 可接收的子进程结果。"""

    return subprocess.CompletedProcess(["adb"], returncode, stdout, stderr)


def png_chunk(kind: bytes, payload: bytes) -> bytes:
    """按 PNG 格式编码带 CRC 的单个数据块。"""

    body = kind + payload
    return struct.pack(">I", len(payload)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)


def valid_png(idat: bytes | None = None, *, interlace: int = 0) -> bytes:
    """生成一张 1×1 RGBA PNG，供离线截图传输测试使用。"""

    if idat is None:
        idat = zlib.compress(b"\x00\xff\x00\x00\xff")
    header = struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, interlace)
    return (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", header)
        + png_chunk(b"IDAT", idat)
        + png_chunk(b"IEND", b"")
    )


class DeviceReadTests(unittest.TestCase):
    """用合成的 ADB 输出验证 D1 读取接口，不代表实机验收。"""

    def setUp(self) -> None:
        """为每个测试准备隔离的 trace 文件和显式绑定设备。"""

        self.directory = tempfile.TemporaryDirectory()
        self.trace = TraceContext.create("read_test", log_dir=self.directory.name)
        self.device = AndroidAdbDevice(
            "serial-for-test", config=AdbConfig("adb-custom"), trace=self.trace
        )

    def tearDown(self) -> None:
        """移除测试期间创建的本机日志文件。"""

        self.directory.cleanup()

    def assert_failed_public_trace(self, error: DeviceOperationError, operation: str) -> None:
        """确认公共解析失败拥有失败事件，且底层 ADB 成功状态单独保留。"""

        self.assertEqual(error.operation, operation)
        self.assertIsNotNone(error.operation_id)
        records = [
            json.loads(line)
            for line in Path(self.trace.log_path).read_text(encoding="utf-8").splitlines()
        ]
        public_events = [
            record for record in records
            if record["operation_id"] == error.operation_id and record["operation"] == operation
        ]
        self.assertEqual([record["event"] for record in public_events], ["start", "end"])
        self.assertEqual(public_events[-1]["status"], "failed")
        command_operation_ids = {
            record["operation_id"]
            for record in records
            if record["operation"] == operation
            and record["parent_operation_id"] == error.operation_id
            and record["event"] == "start"
        }
        command_results = [
            record for record in records
            if record["operation"] == "adb_command"
            and record["parent_operation_id"] in command_operation_ids
            and record["event"] == "end"
        ]
        self.assertTrue(command_results)
        self.assertEqual(command_results[0]["status"], "ok")

    def test_foreground_activity_parses_resumed_record_and_binds_target(self) -> None:
        """解析常见的 resumed Activity 记录并固定选择绑定 serial。"""

        output = (
            "ACTIVITY MANAGER ACTIVITIES (dumpsys activity activities)\n"
            "mResumedActivity: ActivityRecord{aa12 u0 com.example.app/.MainActivity t42}\n"
        )
        with patch("actions.device.android_adb.subprocess.run", return_value=completed_text(output)) as run:
            result = self.device.get_foreground_app(timeout_s=2.5, parent_operation_id="boss-op-7")

        self.assertEqual((result.package, result.activity), ("com.example.app", ".MainActivity"))
        self.assertEqual(
            run.call_args.args[0],
            ["adb-custom", "-s", "serial-for-test", "shell", "dumpsys", "activity", "activities"],
        )
        self.assertLessEqual(run.call_args.kwargs["timeout"], 2.5)
        self.assertGreater(run.call_args.kwargs["timeout"], 0)
        self.assertFalse(run.call_args.kwargs["shell"])
        records = [
            json.loads(line)
            for line in Path(self.trace.log_path).read_text(encoding="utf-8").splitlines()
        ]
        public_operation_ids = {
            record["operation_id"]
            for record in records
            if record["operation"] == "get_foreground_app"
            and record["event"] == "start"
            and record["parent_operation_id"] == "boss-op-7"
        }
        self.assertEqual(len(public_operation_ids), 1)

    def test_foreground_no_information_is_distinct_from_invalid_output(self) -> None:
        """合法的无前台记录返回空字段，空白或不支持格式报告 invalid_output。"""

        for output in (
            "ACTIVITY MANAGER ACTIVITIES (dumpsys activity activities)\nmResumedActivity: null\n",
            "ACTIVITY MANAGER ACTIVITIES (dumpsys activity activities)\n",
        ):
            with self.subTest(output=output), patch(
                "actions.device.android_adb.subprocess.run", return_value=completed_text(output)
            ):
                result = self.device.get_foreground_app()
                self.assertIsNone(result.package)
                self.assertIsNone(result.activity)

        for output in (
            "",
            "unrecognized output",
            "mResumedActivity: ActivityRecord{broken",
            "mResumedActivity: ActivityRecord{u0 com.first/.One}\n"
            "topResumedActivity=ActivityRecord{u0 com.second/.Two}",
        ):
            with self.subTest(output=output), patch(
                "actions.device.android_adb.subprocess.run", return_value=completed_text(output)
            ):
                with self.assertRaises(DeviceOperationError) as raised:
                    self.device.get_foreground_app()
                self.assertEqual(raised.exception.reason, "invalid_output")
                self.assert_failed_public_trace(raised.exception, "get_foreground_app")

    def test_screen_size_uses_current_rotation_and_one_total_budget(self) -> None:
        """读取物理尺寸和活动视口方向，并向两条命令传入同一预算起点。"""

        responses = [
            completed_text("Physical size: 1080x2400\n"),
            completed_text(
                "DisplayViewport{type=INTERNAL, valid=true, isActive=true, displayId=0, "
                "orientation=1, logicalFrame=Rect(0, 0 - 2400, 1080)}\n"
            ),
        ]
        with (
            patch("actions.device.android_adb.subprocess.run", side_effect=responses) as run,
            patch.object(self.device, "_run_device_command", wraps=self.device._run_device_command) as command,
        ):
            size = self.device.get_screen_size(timeout_s=3.0)

        self.assertEqual((size.width, size.height), (2400, 1080))
        self.assertEqual(run.call_count, 2)
        self.assertEqual(command.call_count, 2)
        self.assertEqual(
            [call.kwargs["started_at"] for call in command.call_args_list],
            [command.call_args_list[0].kwargs["started_at"]] * 2,
        )
        self.assertTrue(all(call.kwargs["timeout_s"] == 3.0 for call in command.call_args_list))
        self.assertEqual(run.call_args_list[1].args[0][1:], ["-s", "serial-for-test", "shell", "dumpsys", "input"])

    def test_screen_size_supports_named_input_viewports(self) -> None:
        """支持新版命名视口格式，并容忍同一主显示方向在不同区段重复。"""

        rotation_output = (
            "Viewport INTERNAL: displayId=0, orientation=0, logicalFrame=[0,0][1080,2400]\n"
            "Viewport EXTERNAL: displayId=1, orientation=1, logicalFrame=[0,0][1920,1080]\n"
            "Viewport INTERNAL: displayId=0, orientation=0, logicalFrame=[0,0][1080,2400]\n"
        )
        responses = [
            completed_text("Physical size: 1080x2400\n"),
            completed_text(rotation_output),
        ]
        with patch("actions.device.android_adb.subprocess.run", side_effect=responses):
            size = self.device.get_screen_size()

        self.assertEqual((size.width, size.height), (1080, 2400))

    def test_screen_size_rejects_bad_dimensions_or_missing_active_viewport(self) -> None:
        """损坏尺寸和缺少主显示活动方向时不得返回猜测值。"""

        scenarios = (
            ("Physical size: 0x2400\n", None),
            ("Physical size: 1080x2400\n", "input service output changed"),
            (
                "Physical size: 1080x2400\n",
                "Viewport INTERNAL: displayId=0, orientation=0\n"
                "Viewport INTERNAL: displayId=0, orientation=1\n",
            ),
        )
        for size_output, rotation_output in scenarios:
            with self.subTest(size_output=size_output, rotation_output=rotation_output):
                with patch(
                    "actions.device.android_adb.subprocess.run",
                    side_effect=[completed_text(size_output)]
                    if rotation_output is None
                    else [completed_text(size_output), completed_text(rotation_output)],
                ) as run:
                    with self.assertRaises(DeviceOperationError) as raised:
                        self.device.get_screen_size()
                self.assertEqual(raised.exception.reason, "invalid_output")
                self.assert_failed_public_trace(raised.exception, "get_screen_size")
                self.assertEqual(run.call_count, 1 if rotation_output is None else 2)

    def test_dump_ui_uses_unique_remote_file_cleans_it_and_keeps_page_out_of_trace(self) -> None:
        """成功采集时验证 XML、专属路径、清理命令和正文不入日志。"""

        xml = '<hierarchy><node text="private page text" /></hierarchy>'
        responses = [
            completed_text("UI hierarchy dumped to: ignored\n"),
            completed_text(xml),
            completed_text(),
        ]
        with (
            patch("actions.device.android_adb.subprocess.run", side_effect=responses) as run,
            patch.object(self.device, "_run_device_command", wraps=self.device._run_device_command) as command,
        ):
            result = self.device.dump_ui(timeout_s=4.0)

        self.assertEqual(result, xml)
        self.assertEqual(run.call_count, 3)
        dump_args, cat_args, cleanup_args = [call.args[0] for call in run.call_args_list]
        remote_path = dump_args[-1]
        self.assertTrue(remote_path.startswith("/sdcard/window_dump_"))
        self.assertTrue(remote_path.endswith(".xml"))
        self.assertEqual(cat_args[-1], remote_path)
        self.assertEqual(cleanup_args[-1], remote_path)
        self.assertEqual(cleanup_args[-3:-1], ["rm", "-f"])
        self.assertTrue(command.call_args_list[0].kwargs["may_have_side_effects"])
        self.assertFalse(command.call_args_list[1].kwargs["may_have_side_effects"])
        self.assertTrue(command.call_args_list[2].kwargs["may_have_side_effects"])
        self.assertEqual(
            [call.kwargs["started_at"] for call in command.call_args_list],
            [command.call_args_list[0].kwargs["started_at"]] * 3,
        )
        self.assertNotIn("private page text", Path(self.trace.log_path).read_text(encoding="utf-8"))

    def test_dump_ui_invalid_xml_survives_cleanup_failure(self) -> None:
        """读取错误保持为首要异常，清理失败通过 exception note 保留。"""

        responses = [
            completed_text("dumped"),
            completed_text('<hierarchy><node text="private page text">'),
            completed_text(stderr="cleanup failure", returncode=1),
        ]
        with patch("actions.device.android_adb.subprocess.run", side_effect=responses):
            with self.assertRaises(DeviceOperationError) as raised:
                self.device.dump_ui()

        self.assertEqual(raised.exception.reason, "invalid_output")
        self.assertEqual(raised.exception.operation, "dump_ui")
        self.assertTrue(raised.exception.effect_may_have_occurred)
        self.assert_failed_public_trace(raised.exception, "dump_ui")
        self.assertTrue(any("cleanup also failed" in note for note in raised.exception.__notes__))
        self.assertNotIn("private page text", str(raised.exception))
        self.assertNotIn("private page text", Path(self.trace.log_path).read_text(encoding="utf-8"))

    def test_dump_ui_reports_cleanup_failure_after_successful_read(self) -> None:
        """主读取成功但临时文件清理失败时，明确报告清理错误。"""

        responses = [
            completed_text("dumped"),
            completed_text("<hierarchy />"),
            completed_text(stderr="cleanup failure", returncode=1),
        ]
        with patch("actions.device.android_adb.subprocess.run", side_effect=responses):
            with self.assertRaises(DeviceOperationError) as raised:
                self.device.dump_ui()

        self.assertEqual(raised.exception.reason, "command_failed")
        self.assertEqual(raised.exception.operation, "dump_ui")

    def test_screenshot_returns_valid_png_bytes_without_text_conversion(self) -> None:
        """截图命令使用二进制 stdout 并原样返回经验证的 PNG 字节。"""

        image = valid_png()
        completed = subprocess.CompletedProcess(["adb"], 0, image, b"")
        with patch("actions.device.android_adb.subprocess.run", return_value=completed) as run:
            result = self.device.screenshot()

        self.assertEqual(result, image)
        self.assertIsInstance(result, bytes)
        self.assertFalse(run.call_args.kwargs["text"])
        self.assertEqual(
            run.call_args.args[0],
            ["adb-custom", "-s", "serial-for-test", "exec-out", "screencap", "-p"],
        )

    def test_screenshot_rejects_non_png_and_corrupt_image_stream(self) -> None:
        """缺失 PNG 签名或压缩图像流损坏时抛 invalid_output。"""

        for image in (b"not a png", valid_png(b"corrupt"), valid_png(zlib.compress(b"\x00"))):
            with self.subTest(image=image[:16]):
                completed = subprocess.CompletedProcess(["adb"], 0, image, b"")
                with patch("actions.device.android_adb.subprocess.run", return_value=completed):
                    with self.assertRaises(DeviceOperationError) as raised:
                        self.device.screenshot()
                self.assertEqual(raised.exception.reason, "invalid_output")
                self.assert_failed_public_trace(raised.exception, "screenshot")

    def test_screenshot_accepts_adam7_interlacing(self) -> None:
        """验证截图校验器支持合法的 Adam7 交错 PNG。"""

        image = valid_png(interlace=1)
        completed = subprocess.CompletedProcess(["adb"], 0, image, b"")
        with patch("actions.device.android_adb.subprocess.run", return_value=completed):
            self.assertEqual(self.device.screenshot(), image)


if __name__ == "__main__":
    unittest.main()
