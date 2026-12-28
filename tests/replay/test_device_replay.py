"""验证只读 ReplayDevice 的固定帧、业务读取和写拒绝合同。"""

from __future__ import annotations

import socket
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from actions.boss import BossActionError, BossActions
from actions.boss.messages import ConversationRef
from actions.boss.messages.chat import _message_overlap
from actions.boss.navigation import BOSS_PACKAGE
from actions.boss.types import PageKind
from actions.device.interface import DeviceKey, DeviceOperationError, DeviceState, ForegroundApp
from actions.device.trace import TraceContext
from actions.device.text_input import InputMethodSession
from tests.replay.catalog import catalog_usable_cached, load_catalog, load_catalog_cached
from tests.replay.device import ReplayDevice
from tests.replay.labels import strict_label
from tests.replay.sequence import SequenceError, load_sequence, validate_sequence
from tests.replay.sequence_fixtures import (
    SYNTHETIC_CHAT_ACTIVITY,
    SYNTHETIC_COMPANY,
    SYNTHETIC_CONTACT,
    SYNTHETIC_PACKAGE,
    synthetic_catalog,
    synthetic_chat_entry,
    synthetic_chat_xml,
    synthetic_frame,
    synthetic_sequence,
    synthetic_sequence_file,
)


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
CORPUS_ROOT = REPOSITORY_ROOT / "data" / "acceptance"
CATALOG_PATH = REPOSITORY_ROOT / "data" / "analysis" / "replay" / "catalog.json"
HAS_LOCAL_CATALOG = catalog_usable_cached(CATALOG_PATH, CORPUS_ROOT)
READERS = (
    "get_state", "get_foreground_app", "get_screen_size", "dump_ui", "screenshot",
)
WRITERS = (
    "launch_app", "tap", "swipe", "long_press", "input_text",
    "prepare_text_input", "restore_text_input", "press_key",
)


def _runs() -> list[dict[str, object]]:
    """加载本机 catalog，不把语料路径放入断言或测试输出。"""

    return load_catalog_cached(CATALOG_PATH, CORPUS_ROOT)["runs"]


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
                    self.assertIsNone(frame["foreground"])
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


class VirtualReplayDeviceTests(unittest.TestCase):
    """独立合成回归覆盖默认拒绝、虚拟转移、分类匹配和零外部派发。"""

    def setUp(self) -> None:
        """创建九帧配对 XML/PNG 和八种操作，无需本机 catalog。"""
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.frames, self.description = synthetic_sequence(self.root)
        self.sequence = validate_sequence(self.description, self.frames)
        self.invocations = (
            ("launch_app", ("synthetic.package",), {}),
            ("tap", (1, 1), {}),
            ("swipe", (1, 2, 1, 0, 50), {}),
            ("long_press", (0, 0, 50), {}),
            ("prepare_text_input", ("synthetic.keyboard",), {}),
            ("input_text", ("synthetic-input-body",), {"replace_existing": True}),
            ("restore_text_input", (InputMethodSession("old", "new", True, True),), {}),
            ("press_key", (DeviceKey.BACK,), {}),
        )

    def _device(self, **kwargs: object) -> ReplayDevice:
        """把首帧绑定到已校验序列，供各测试选择是否启用虚拟写。"""
        return ReplayDevice(self.frames[0], self.root, trace=None, sequence=self.sequence, **kwargs)

    def test_default_rejects_all_eight_writes(self) -> None:
        """未提供及提供转移表两种构造默认均拒绝全部八种写，当前帧不变。"""
        for sequence in (None, self.sequence):
            device = ReplayDevice(self.frames[0], self.root, trace=None, sequence=sequence)
            for operation, args, kwargs in self.invocations:
                with self.subTest(operation=operation, sequence_present=sequence is not None):
                    with self.assertRaises(DeviceOperationError) as raised:
                        getattr(device, operation)(*args, **kwargs)
                    self.assertEqual(raised.exception.reason, "replay_write_unsupported")
                    self.assertEqual(raised.exception.operation, operation)
                    self.assertFalse(raised.exception.effect_may_have_occurred)
                    self.assertIs(device.frame, self.frames[0])
            self.assertEqual(device.calls, [item[0] for item in self.invocations])
            self.assertEqual(device.virtual_calls, [])

    def test_all_writes_advance_reads_and_record_without_external_io(self) -> None:
        """八次虚拟写各推进一帧，读取新 XML/PNG/前台/尺寸且不启动进程或联网。"""
        with ExitStack() as stack:
            guards = [stack.enter_context(patch(target, side_effect=AssertionError("external_io")))
                      for target in ("subprocess.Popen", "socket.socket", "socket.create_connection",
                                     "socket.getaddrinfo")]
            device = self._device(allow_virtual_transitions=True)
            session = None
            for number, (operation, args, kwargs) in enumerate(self.invocations, start=1):
                with self.subTest(operation=operation):
                    before_xml, before_png = device.dump_ui(), device.screenshot()
                    if operation == "restore_text_input":
                        args = (session,)
                    result = getattr(device, operation)(*args, **kwargs)
                    if operation == "prepare_text_input":
                        self.assertIsInstance(result, InputMethodSession)
                        session = result
                    self.assertEqual(device.frame["frame_id"], self.frames[number]["frame_id"])
                    self.assertNotEqual(device.dump_ui(), before_xml)
                    self.assertNotEqual(device.screenshot(), before_png)
                    self.assertEqual(device.dump_ui(), device.dump_ui())
                    self.assertEqual(device.get_foreground_app().activity, f"Frame{number}")
                    self.assertEqual(device.get_screen_size().width, 3)
                    self.assertIs(device.get_state(), DeviceState.READY)
                    self.assertEqual(len(device.virtual_calls), number)
                    self.assertEqual(device.virtual_calls[-1], self.description["transitions"][number - 1])
            self.assertEqual([name for name in device.calls if name in WRITERS],
                             [item[0] for item in self.invocations])
            for guard in guards:
                guard.assert_not_called()
        for sensitive in ("synthetic-input-body", "synthetic.package", "synthetic.keyboard"):
            self.assertNotIn(sensitive, repr(device.virtual_calls))

    def test_missing_transition_does_not_advance_or_record_success(self) -> None:
        """来源帧不匹配或目标类别不匹配均明确失败，不消费帧或记录成功。"""
        device = self._device(allow_virtual_transitions=True)
        for after_launch in (False, True):
            with self.subTest(after_launch=after_launch):
                if after_launch:
                    device.launch_app("synthetic.package")
                before = device.frame
                calls = list(device.virtual_calls)
                before_xml, before_png = device.dump_ui(), device.screenshot()
                with self.assertRaises(DeviceOperationError) as raised:
                    device.tap(0, 0)
                self.assertEqual(raised.exception.reason, "replay_transition_missing")
                self.assertFalse(raised.exception.effect_may_have_occurred)
                self.assertIs(device.frame, before)
                self.assertEqual(device.virtual_calls, calls)
                self.assertEqual(device.dump_ui(), before_xml)
                self.assertEqual(device.screenshot(), before_png)
        self.assertEqual(device.calls.count("tap"), 2)

    def test_normalizes_regions_directions_and_parameter_categories(self) -> None:
        """九宫格、滑动主方向、按键和输入类别匹配，原始正文不参与签名。"""
        cases = [
            ("tap", (x, y), {}, f"{row}_{column}", None)
            for y, row in enumerate(("top", "middle", "bottom"))
            for x, column in enumerate(("left", "center", "right"))
        ]
        cases += [
            ("swipe", (1, 1, x, y, 75), {}, "middle_center", direction)
            for x, y, direction in ((1, 0, "up"), (1, 2, "down"), (0, 1, "left"),
                                    (2, 1, "right"), (1, 1, "stationary"), (2, 0, "up"))
        ]
        cases += [
            ("input_text", (body,), {"replace_existing": replace}, "keyboard", parameter)
            for body, replace, parameter in (("synthetic-a", False, "append"),
                                              ("synthetic-b", False, "append"),
                                              ("synthetic-c", True, "replace"))
        ]
        cases += [("press_key", (key,), {}, "system", key.value) for key in DeviceKey]
        for operation, args, kwargs, target, parameter in cases:
            with self.subTest(operation=operation, target=target, parameter=parameter):
                signature = {"operation": operation, "target": target, "parameter": parameter}
                row = {"from_frame": "synthetic-0", "to_frame": "synthetic-8", "signature": signature}
                sequence = validate_sequence({**self.description, "transitions": [row]}, self.frames)
                device = ReplayDevice(self.frames[0], self.root, trace=None, sequence=sequence,
                                      allow_virtual_transitions=True)
                getattr(device, operation)(*args, **kwargs)
                self.assertIs(device.frame, self.frames[-1])
                self.assertEqual(device.virtual_calls, [row])

    def test_missing_metadata_or_invalid_coordinates_do_not_advance(self) -> None:
        """无屏幕尺寸或坐标越界时不猜区域、不推进、不产生成功记录。"""
        for point in ((-1, 0), (3, 0), (0, True), (0, 0)):
            with self.subTest(point=point):
                device = self._device(allow_virtual_transitions=True)
                if point == (0, 0):
                    device.frame = {**device.frame, "screen_size": None}
                before = device.frame
                with self.assertRaises(DeviceOperationError) as raised:
                    device.tap(*point)
                self.assertEqual(raised.exception.reason, "replay_target_unavailable")
                self.assertFalse(raised.exception.effect_may_have_occurred)
                self.assertIs(device.frame, before)
                self.assertEqual(device.virtual_calls, [])

    def test_virtual_mode_requires_sequence_containing_initial_frame(self) -> None:
        """虚拟模式没有序列或初始帧不在序列内时明确拒绝构造。"""
        for sequence, frame in ((None, self.frames[0]), (self.sequence, {"frame_id": "absent"})):
            with self.subTest(sequence_present=sequence is not None):
                with self.assertRaisesRegex(SequenceError, "^sequence_start_frame_missing$"):
                    ReplayDevice(frame, self.root, trace=None, sequence=sequence,
                                 allow_virtual_transitions=True)

    def test_read_transitions_require_explicit_virtual_sequence_frames(self) -> None:
        """只读转移必须显式启用虚拟模式且来源、目标帧都在已校验序列内。"""
        cases = (
            {"allow_virtual_transitions": False, "sequence": self.sequence,
             "read_transitions": {"synthetic-0": "synthetic-1"}},
            {"allow_virtual_transitions": True, "sequence": self.sequence,
             "read_transitions": {"absent": "synthetic-1"}},
            {"allow_virtual_transitions": True, "sequence": self.sequence,
             "read_transitions": {"synthetic-0": "absent"}},
        )
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaisesRegex(SequenceError, "^sequence_read_transition_invalid$"):
                    ReplayDevice(self.frames[0], self.root, trace=None, **kwargs)


class SyntheticStructureReplayTests(unittest.TestCase):
    """用纯合成结构 catalog/序列验证聊天读取、虚拟多屏滚动与零外部派发。"""

    _REF = ConversationRef(contact=SYNTHETIC_CONTACT, company=SYNTHETIC_COMPANY)
    _EXTERNAL_IO_TARGETS = (
        "subprocess.Popen", "socket.socket", "socket.create_connection", "socket.getaddrinfo",
    )

    def setUp(self) -> None:
        """为每个合成结构场景创建隔离临时目录和 trace。"""
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.trace = TraceContext.create(
            "synthetic-structure-device", log_dir=self.root / "logs",
        )

    def _frame(self, frame_id: str, xml: str) -> dict[str, object]:
        """构造合成聊天帧规格。"""
        return synthetic_frame(
            frame_id, xml, package=SYNTHETIC_PACKAGE,
            activity=SYNTHETIC_CHAT_ACTIVITY, page_type="chat",
        )

    def test_read_conversation_parses_clipped_chat_structure_without_writes(self) -> None:
        """合成聊天帧首尾裁切、空残片、未知方向卡片与缺边界消息均可原样读取。"""
        xml = synthetic_chat_xml(messages=(
            synthetic_chat_entry(
                "inbound", message_id="clip-top", text="合成顶部裁切", bounds=(0, 20, 280, 100),
            ),
            synthetic_chat_entry("empty_card", bounds=(10, 105, 290, 140)),
            synthetic_chat_entry(
                "date", text="12-25 08:40 合成日期分隔", bounds=(10, 145, 290, 175),
            ),
            synthetic_chat_entry(
                "unknown_card", message_id="unknown-card", text="合成未知方向卡片",
                bounds=(10, 180, 290, 230),
            ),
            synthetic_chat_entry(
                "card", message_id="top-action-card", text="已请求交换微信",
                bounds=(10, 235, 290, 295),
            ),
            synthetic_chat_entry(
                "outbound", message_id="missing-bounds", text="合成缺少边界回复",
            ),
            synthetic_chat_entry(
                "outbound", message_id="clip-bottom", text="合成底部裁切回复",
                bounds=(10, 320, 280, 370),
            ),
        ))
        catalog_path = synthetic_catalog(self.root, [self._frame("chat-structure", xml)])
        loaded = load_catalog(catalog_path, self.root)["runs"][0]["frames"]
        device = ReplayDevice(loaded[0], self.root, trace=self.trace)
        with ExitStack() as stack:
            guards = [
                stack.enter_context(patch(target, side_effect=AssertionError("external_io")))
                for target in self._EXTERNAL_IO_TARGETS
            ]
            view = BossActions(device, boss_package=SYNTHETIC_PACKAGE).read_conversation(
                timeout_s=2.0, expected_ref=self._REF,
            )
            for guard in guards:
                guard.assert_not_called()
        self.assertIs(view.page.kind, PageKind.CHAT)
        self.assertEqual(view.read_scope, "current_viewport")
        self.assertEqual(view.missing_or_truncated, ())
        self.assertTrue(view.latest_tail_visible)
        self.assertEqual([item.boundary_clipped for item in view.messages],
                         [True, False, False, False, False, False, True])
        self.assertEqual([item.message_id for item in view.messages], [
            "clip-top", None, None, "unknown-card", "top-action-card",
            "missing-bounds", "clip-bottom",
        ])
        self.assertEqual([item.content for item in view.messages], [
            "合成顶部裁切", None, "12-25 08:40 合成日期分隔", "合成未知方向卡片",
            "已请求交换微信", "合成缺少边界回复", "合成底部裁切回复",
        ])
        self.assertIsNone(view.messages[5].bounds)
        self.assertEqual(device.calls, ["get_foreground_app", "dump_ui"])
        self.assertEqual(device.virtual_calls, [])
        self.assertEqual(device.virtual_read_calls, [])

    def test_virtual_scroll_transitions_cover_overlap_gap_and_no_progress(self) -> None:
        """多屏虚拟转移展示重叠、缺口与无进展，写未命中不推进且零外部派发。"""
        tail_messages = (
            synthetic_chat_entry(
                "inbound", message_id="m3", text="合成消息三", bounds=(10, 70, 290, 130),
            ),
            synthetic_chat_entry(
                "outbound", message_id="m4", text="合成回复四", bounds=(10, 150, 290, 210),
            ),
        )
        older_messages = (
            synthetic_chat_entry(
                "inbound", message_id="m1", text="合成消息一", bounds=(10, 70, 290, 130),
            ),
            synthetic_chat_entry(
                "outbound", message_id="m2", text="合成回复二", bounds=(10, 150, 290, 210),
            ),
            synthetic_chat_entry(
                "inbound", message_id="m3", text="合成消息三", bounds=(10, 230, 290, 290),
            ),
        )
        gap_messages = (
            synthetic_chat_entry(
                "inbound", message_id="m8", text="合成更早消息", bounds=(10, 70, 290, 130),
            ),
            synthetic_chat_entry(
                "outbound", message_id="m9", text="合成更早回复", bounds=(10, 150, 290, 210),
            ),
        )
        frames = [
            self._frame("tail", synthetic_chat_xml(messages=tail_messages)),
            self._frame("older", synthetic_chat_xml(messages=older_messages)),
            self._frame("gap", synthetic_chat_xml(messages=gap_messages)),
            self._frame("repeated", synthetic_chat_xml(messages=gap_messages)),
        ]
        catalog_path = synthetic_catalog(self.root, frames)
        loaded = load_catalog(catalog_path, self.root)["runs"][0]["frames"]
        by_id = {frame["frame_id"]: frame for frame in loaded}
        transitions = (
            ("tail", "older", "swipe", "top_center", "down"),
            ("older", "gap", "swipe", "top_center", "down"),
            ("gap", "repeated", "swipe", "top_center", "down"),
            ("tail", "older", "swipe", "middle_center", "down"),
        )
        sequence = load_sequence(
            synthetic_sequence_file(
                self.root, ("tail", "older", "gap", "repeated"), transitions,
            ),
            loaded,
        )
        device = ReplayDevice(
            by_id["tail"], self.root, trace=self.trace, sequence=sequence,
            allow_virtual_transitions=True,
        )
        actions = BossActions(device, boss_package=SYNTHETIC_PACKAGE)
        history_device = ReplayDevice(
            by_id["tail"], self.root, trace=self.trace, sequence=sequence,
            allow_virtual_transitions=True,
        )
        history_actions = BossActions(history_device, boss_package=SYNTHETIC_PACKAGE)
        with ExitStack() as stack:
            guards = [
                stack.enter_context(patch(target, side_effect=AssertionError("external_io")))
                for target in self._EXTERNAL_IO_TARGETS
            ]
            view1 = actions.scroll_conversation(
                "up", timeout_s=2.0, expected_ref=self._REF,
            )
            self.assertEqual(device.frame["frame_id"], "older")
            self.assertEqual([item.message_id for item in view1.messages], ["m1", "m2", "m3"])
            self.assertEqual(len(view1.overlap_evidence), 1)

            view2 = actions.scroll_conversation(
                "up", timeout_s=2.0, expected_ref=self._REF,
            )
            self.assertEqual(device.frame["frame_id"], "gap")
            self.assertEqual([item.message_id for item in view2.messages], ["m8", "m9"])
            self.assertEqual(view2.overlap_evidence, ())

            view3 = actions.scroll_conversation(
                "up", timeout_s=2.0, expected_ref=self._REF,
            )
            self.assertEqual(device.frame["frame_id"], "repeated")
            self.assertEqual(view3.messages, view2.messages)
            self.assertEqual(view3.context_ref, view2.context_ref)
            self.assertEqual(view3.overlap_evidence, _message_overlap(view2.messages))

            before_miss = device.frame
            successful_before_miss = len(device.virtual_calls)
            with self.assertRaises(BossActionError) as raised:
                actions.scroll_conversation("down", timeout_s=2.0, expected_ref=self._REF)
            self.assertEqual(raised.exception.reason, "replay_transition_missing")
            self.assertIs(device.frame, before_miss)
            self.assertEqual(len(device.virtual_calls), successful_before_miss)

            history_view = history_actions.scroll_conversation(
                "up", timeout_s=2.0, expected_ref=self._REF,
                swipe_fraction=0.2, swipe_duration_ms=900,
            )
            self.assertEqual(history_device.frame["frame_id"], "older")
            self.assertEqual(
                [item.message_id for item in history_view.messages], ["m1", "m2", "m3"],
            )
            self.assertEqual(history_device.virtual_calls[-1]["signature"], {
                "operation": "swipe", "target": "middle_center", "parameter": "down",
            })
            self.assertEqual(history_device.calls.count("swipe"), 1)
            for guard in guards:
                guard.assert_not_called()
        self.assertEqual(
            [call["signature"] for call in device.virtual_calls],
            [
                {"operation": "swipe", "target": "top_center", "parameter": "down"},
                {"operation": "swipe", "target": "top_center", "parameter": "down"},
                {"operation": "swipe", "target": "top_center", "parameter": "down"},
            ],
        )
        self.assertEqual(len(history_device.virtual_calls), 1)
        self.assertEqual(
            [call for call in device.calls if call in WRITERS],
            ["swipe", "swipe", "swipe", "swipe"],
        )
        self.assertEqual(
            [call for call in history_device.calls if call in WRITERS], ["swipe"],
        )


if __name__ == "__main__":
    unittest.main()
