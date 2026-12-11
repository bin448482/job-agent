"""验证只读 ReplayDevice 的固定帧、业务读取和写拒绝合同。"""

from __future__ import annotations

import socket
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from actions.boss import BossActionError, BossActions
from actions.boss.navigation import BOSS_PACKAGE
from actions.boss.types import PageKind
from actions.device.interface import DeviceKey, DeviceOperationError, DeviceState, ForegroundApp
from actions.device.trace import TraceContext
from tests.replay.catalog import load_catalog
from tests.replay.device import ReplayDevice
from tests.replay.labels import strict_label


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
CORPUS_ROOT = REPOSITORY_ROOT / "data" / "acceptance"
CATALOG_PATH = REPOSITORY_ROOT / "data" / "analysis" / "replay" / "catalog.json"
HAS_LOCAL_CATALOG = CORPUS_ROOT.is_dir() and CATALOG_PATH.is_file()
READERS = (
    "get_state", "get_foreground_app", "get_screen_size", "dump_ui", "screenshot",
)
WRITERS = (
    "launch_app", "tap", "swipe", "long_press", "input_text",
    "prepare_text_input", "restore_text_input", "press_key",
)


def _runs() -> list[dict[str, object]]:
    """加载本机 catalog，不把语料路径放入断言或测试输出。"""

    return load_catalog(CATALOG_PATH, CORPUS_ROOT)["runs"]


def _constructible_frames() -> list[tuple[dict[str, object], dict[str, object]]]:
    """返回拥有明确配对 XML/PNG 的帧及其设备元数据。"""

    result = []
    for run in _runs():
        for frame in run["frames"]:
            files = frame["files"]
            if frame["pair_status"] == "paired" and files.get("xml") and files.get("png"):
                result.append((run, frame))
    return result


def _usable_size(value: object) -> bool:
    """只接受来自 catalog 的正整数屏幕宽高，不推导缺失尺寸。"""

    return isinstance(value, dict) and all(
        isinstance(value.get(key), int) and not isinstance(value[key], bool)
        and value[key] > 0 for key in ("width", "height")
    )


def _strict_frames() -> list[tuple[dict[str, object], dict[str, object]]]:
    """只接受已审核标签、明确配对、前台與尺寸齐全的严格帧。"""

    return [
        (run, frame) for run, frame in _constructible_frames()
        if strict_label(frame)
        and frame.get("foreground") is not None
        and any(_usable_size(value) for value in (
            run.get("device_profile"), frame.get("screen_size"),
        ))
        and frame.get("unusable_reason") is None
    ]


@unittest.skipUnless(HAS_LOCAL_CATALOG, "local corpus unavailable: catalog or paired corpus missing")
class ReplayDeviceTests(unittest.TestCase):
    """检查真实本机帧的读取边界以及完全拒绝设备写操作。"""

    def setUp(self) -> None:
        """为每个测试建立可清理的本机 trace 目录。"""

        self.temp = tempfile.TemporaryDirectory()
        self.trace = TraceContext.create("replay_device_test", log_dir=self.temp.name)

    def tearDown(self) -> None:
        """移除测试 trace 文件。"""

        self.temp.cleanup()

    def _device(self, run: dict[str, object], frame: dict[str, object]) -> ReplayDevice:
        """以一帧和其所属 run 的屏幕尺寸构造设备。"""

        return ReplayDevice(
            frame, CORPUS_ROOT, trace=self.trace, screen_size=run.get("device_profile"),
        )

    def _strict_reads(
        self,
        action_name: str,
        *,
        page_types: set[str] | None = None,
        required_resources: set[str] | None = None,
    ) -> list[tuple[object, ReplayDevice]]:
        """逐帧断言严格候选的读动作成功，零候选按动作单独 skip 并报告计数。"""

        frames = []
        for run, frame in _strict_frames():
            if page_types and frame["page_type"] not in page_types:
                continue
            if required_resources:
                root = ET.parse(CORPUS_ROOT / frame["files"]["xml"]).getroot()
                resources = {node.attrib.get("resource-id", "").rsplit("/", 1)[-1]
                             for node in root.iter()}
                if not required_resources.issubset(resources):
                    continue
            frames.append((run, frame))
        if not frames:
            print(f"replay_strict_read={action_name} strict_frames=0 successes=0 "
                  f"skip=zero_strict_fixture:{action_name}")
            self.skipTest(f"zero_strict_fixture:{action_name}")
        results = []
        for run, frame in frames:
            with self.subTest(action=action_name, frame_id=frame["frame_id"]):
                device = self._device(run, frame)
                result = getattr(BossActions(device), action_name)(timeout_s=2.0)
                self.assertFalse(set(device.calls) & set(WRITERS))
                results.append((result, device))
        print(f"replay_strict_read={action_name} strict_frames={len(frames)} successes={len(results)}")
        return results

    def test_protocol_members_and_fixed_frame_reads(self) -> None:
        """实现 13 个协议成员，且 B1 无前台帧仍可原样读其配对数据。"""

        b1 = next(
            ((run, frame) for run, frame in _constructible_frames()
             if run["producer"] == "b1_open"),
            None,
        )
        if b1 is None:
            self.skipTest("zero_fixture:b1_paired_frame")
        run, frame = b1
        device = self._device(run, frame)
        self.assertEqual(set(READERS + WRITERS), {
            name for name in READERS + WRITERS if callable(getattr(device, name, None))
        })
        self.assertIs(device.get_state(), DeviceState.READY)
        self.assertEqual(device.get_foreground_app().package, None)
        self.assertEqual(device.get_screen_size().width, run["device_profile"]["width"])
        first_xml = device.dump_ui()
        first_png = device.screenshot()
        self.assertEqual(device.dump_ui(), first_xml)
        self.assertEqual(device.screenshot(), first_png)
        self.assertTrue(first_xml.startswith("<?xml") or "<hierarchy" in first_xml)
        self.assertTrue(first_png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(device.calls.count("dump_ui"), 2)
        self.assertEqual(device.calls.count("screenshot"), 2)

    def test_strict_frames_require_complete_metadata(self) -> None:
        """严格读帧由审核标签和完整设备元数据共同决定，不固定标签分布或帧数。"""

        frames = [(run, frame) for run in _runs() for frame in run["frames"]]
        self.assertGreater(len(frames), 0)
        reviewed = [(run, frame) for run, frame in frames if strict_label(frame)]
        expected = {
            (run["run_id"], frame["frame_id"]) for run, frame in reviewed
            if frame["pair_status"] == "paired" and frame.get("foreground") is not None
            and any(_usable_size(value) for value in (
                run.get("device_profile"), frame.get("screen_size"),
            ))
            and frame.get("unusable_reason") is None
        }
        strict_frames = _strict_frames()
        actual = {(run["run_id"], frame["frame_id"]) for run, frame in strict_frames}
        self.assertEqual(actual, expected)
        self.assertEqual(len(strict_frames), len(actual))
        for run, frame in strict_frames:
            with self.subTest(frame_id=frame["frame_id"]):
                self.assertTrue(strict_label(frame))
                self.assertEqual(frame["pair_status"], "paired")
                self.assertIsNotNone(frame.get("foreground"))
                self.assertTrue(any(_usable_size(value) for value in (
                    run.get("device_profile"), frame.get("screen_size"),
                )))
        unreplayable = {
            (run["run_id"], frame["frame_id"]) for run, frame in frames
            if frame["pair_status"] != "paired"
        }
        self.assertTrue(actual.isdisjoint(unreplayable))
        print(f"replay_strict_frames={len(strict_frames)} reviewed_label_frames={len(reviewed)}")

    def test_missing_screen_metadata_has_a_fixed_error(self) -> None:
        """cleanup 帧缺屏幕尺寸时返回稳定错误码，不推导或猜测尺寸。"""

        run, frame = next(
            item for item in _constructible_frames()
            if item[0]["producer"] == "cleanup_delete" and item[0].get("device_profile") is None
        )
        device = self._device(run, frame)
        with self.assertRaises(DeviceOperationError) as raised:
            device.get_screen_size()
        self.assertEqual(raised.exception.reason, "replay_metadata_unavailable")
        self.assertFalse(raised.exception.effect_may_have_occurred)

    def test_inspect_page_reads_strict_foreground_frames(self) -> None:
        """在所有严格帧上运行页面识别并核对只读调用。"""

        for result, device in self._strict_reads("inspect_page"):
            self.assertIsInstance(result.kind, PageKind)
            self.assertEqual(result.package, BOSS_PACKAGE)
            self.assertIn("get_foreground_app", device.calls)
            self.assertIn("dump_ui", device.calls)

    def test_read_job_list_reads_strict_structural_frames(self) -> None:
        """按职位列表结构选严格帧，包括 page_type=other 的真实职位列表。"""

        for result, device in self._strict_reads(
            "read_job_list", required_resources={"rv_list", "tv_tab_label", "tv_position_name"},
        ):
            self.assertTrue(result.items)
            self.assertIn(result.status, {"ready", "unclassified", "loading", "empty"})
            self.assertEqual(result.scope, "current_viewport")
            self.assertIn("get_foreground_app", device.calls)
            self.assertIn("dump_ui", device.calls)

    def test_read_job_list_reports_missing_foreground_without_fabrication(self) -> None:
        """职位业务动作依赖前台识别时保守失败，不补造 B1 前台元数据。"""

        run, frame = next(
            (item for item in _constructible_frames() if item[0]["producer"] == "b1_open"),
            (None, None),
        )
        if frame is None:
            self.skipTest("zero_fixture:b1_paired_frame")
        device = self._device(run, frame)
        with self.assertRaises(BossActionError) as raised:
            BossActions(device).read_job_list(timeout_s=2.0)
        self.assertEqual(raised.exception.reason, "unsupported_page")
        self.assertFalse(raised.exception.effect_may_have_occurred)
        self.assertEqual(device.calls, ["get_foreground_app"])
        self.assertFalse(set(device.calls) & set(WRITERS))

    def test_detail_scroll_write_is_rejected_on_real_xml_contract_probe(self) -> None:
        """真实可滚动 B1 XML 配合仅用于分支探测的前台标记时应拒绝滑动。"""

        scrollable = []
        for run, frame in _constructible_frames():
            if run["producer"] != "b1_open":
                continue
            root = ET.parse(CORPUS_ROOT / frame["files"]["xml"]).getroot()
            if any(
                node.attrib.get("resource-id", "").rsplit("/", 1)[-1] == "rv_list"
                and node.attrib.get("scrollable", "").casefold() == "true"
                for node in root.iter()
            ):
                scrollable.append((run, frame))
        if not scrollable:
            self.skipTest("zero_fixture:scrollable_detail_xml")

        for run, frame in scrollable:
            device = self._device(run, frame)
            with patch.object(
                device,
                "get_foreground_app",
                return_value=ForegroundApp(BOSS_PACKAGE, "JobDetailActivity"),
            ):
                try:
                    BossActions(device).read_job_detail(timeout_s=2.0)
                except BossActionError as error:
                    if error.reason != "replay_write_unsupported":
                        continue
                    self.assertFalse(error.effect_may_have_occurred)
                    self.assertIn("swipe", device.calls)
                    self.assertEqual(frame["label_confidence"], "inferred")
                    self.assertNotIn((run, frame), _strict_frames())
                    return
        self.skipTest("zero_fixture:scrollable_detail_write_path")

    def test_read_conversation_list_reads_strict_message_frames(self) -> None:
        """在所有严格消息列表帧上成对读取 XML 与截图。"""

        for result, device in self._strict_reads(
            "read_conversation_list",
            page_types={"messages"},
        ):
            self.assertEqual(result.page.kind, PageKind.MESSAGES)
            self.assertEqual(result.scope, "current_viewport")
            self.assertIn("dump_ui", device.calls)
            self.assertIn("screenshot", device.calls)

    def test_read_conversation_reads_strict_chat_frames(self) -> None:
        """严格聊天帧必须成功读取当前视口，无严格帧时单独记录缺口。"""

        for result, device in self._strict_reads("read_conversation", page_types={"chat"}):
            self.assertEqual(result.page.kind, PageKind.CHAT)
            self.assertEqual(result.read_scope, "current_viewport")
            self.assertTrue(result.messages)
            self.assertIn("dump_ui", device.calls)

    def test_capture_recovery_evidence_reads_strict_paired_frames(self) -> None:
        """在所有严格帧上读取恢复取证，核对 XML 与配对 PNG 均非空。"""

        for result, device in self._strict_reads("capture_recovery_evidence"):
            self.assertTrue(result.ui_xml)
            self.assertTrue(result.screenshot.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertIn("dump_ui", device.calls)
            self.assertIn("screenshot", device.calls)

    def test_all_writes_are_structurally_rejected_without_dispatch(self) -> None:
        """八种写入口均记录调用并拒绝，且没有子进程或网络派发。"""

        run, frame = _constructible_frames()[0]
        device = self._device(run, frame)
        invocations = (
            ("launch_app", ("package",), {}),
            ("tap", (1, 2), {}),
            ("swipe", (1, 2, 3, 4, 50), {}),
            ("long_press", (1, 2, 50), {}),
            ("input_text", ("synthetic",), {}),
            ("prepare_text_input", ("package",), {}),
            ("restore_text_input", (object(),), {}),
            ("press_key", (DeviceKey.BACK,), {}),
        )
        with (
            patch.object(subprocess, "Popen", side_effect=AssertionError("child_process_blocked")) as popen,
            patch.object(subprocess, "run", side_effect=AssertionError("child_process_blocked")) as run_process,
            patch.object(subprocess, "call", side_effect=AssertionError("child_process_blocked")) as call_process,
            patch.object(subprocess, "check_call", side_effect=AssertionError("child_process_blocked")) as check_call,
            patch.object(subprocess, "check_output", side_effect=AssertionError("child_process_blocked")) as check_output,
            patch.object(socket, "create_connection", side_effect=AssertionError("network_blocked")) as connect,
            patch.object(socket.socket, "connect", side_effect=AssertionError("network_blocked")) as socket_connect,
        ):
            for name, args, kwargs in invocations:
                with self.subTest(operation=name):
                    with self.assertRaises(DeviceOperationError) as raised:
                        getattr(device, name)(*args, **kwargs)
                    self.assertEqual(raised.exception.operation, name)
                    self.assertEqual(raised.exception.reason, "replay_write_unsupported")
                    self.assertFalse(raised.exception.effect_may_have_occurred)
                    self.assertEqual(device.calls.count(name), 1)
            popen.assert_not_called()
            run_process.assert_not_called()
            call_process.assert_not_called()
            check_call.assert_not_called()
            check_output.assert_not_called()
            connect.assert_not_called()
            socket_connect.assert_not_called()
        self.assertEqual(Counter(device.calls), Counter({name: 1 for name in WRITERS}))

    def test_unreplayable_frames_return_fixed_reasons(self) -> None:
        """parse_failed 与未配对帧可计数且永不进入严格读取候选。"""

        runs = _runs()
        reasons: Counter[str] = Counter()
        malformed: list[tuple[dict[str, object], dict[str, object]]] = []
        for run in runs:
            for frame in run["frames"]:
                if frame["pair_status"] == "parse_failed":
                    reasons["parse_failed"] += 1
                    malformed.append((run, frame))
                if frame["unusable_reason"]:
                    reasons[frame["unusable_reason"]] += 1
                if frame["pair_status"] != "paired":
                    reasons[f"pair_{frame['pair_status']}"] += 1
        self.assertGreater(len(malformed), 0)
        run, frame = malformed[0]
        device = self._device(run, frame)
        with self.assertRaises(DeviceOperationError) as raised:
            device.dump_ui()
        self.assertEqual(raised.exception.reason, "replay_parse_failed")
        self.assertFalse(raised.exception.effect_may_have_occurred)
        strict_keys = {(run["run_id"], frame["frame_id"]) for run, frame in _strict_frames()}
        unreplayable_keys = {
            (run["run_id"], frame["frame_id"]) for run in runs for frame in run["frames"]
            if frame["pair_status"] != "paired" or frame["unusable_reason"]
        }
        self.assertTrue(strict_keys.isdisjoint(unreplayable_keys))
        self.assertGreater(reasons["metadata_missing"], 0)


if __name__ == "__main__":
    unittest.main()
