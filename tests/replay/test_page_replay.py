"""对本机单帧语料执行脱敏的 BOSS 页面识别回放断言。"""

from __future__ import annotations

import tempfile
import unittest
import xml.etree.ElementTree as ET
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from actions.boss import BossActions, navigation, shortcuts
from actions.boss.messages import MessageDirection, MessageType, _view_from_xml
from actions.boss.navigation import (
    BOSS_PACKAGE, _classify_ui, dialog_roots, job_match_suggestion_dialog,
)
from actions.boss.types import PageKind, PageState
from actions.device.trace import TraceContext
from tests.replay.catalog import load_catalog
from tests.replay.device import ReplayDevice
from tests.replay.jobs_fixtures import HAS_CATALOG, load_frames, xml_for
from tests.replay.labels import strict_label
from tests.replay.sequence import load_sequence
from tests.replay.sequence_fixtures import (
    SYNTHETIC_CHAT_ACTIVITY,
    SYNTHETIC_DETAIL_ACTIVITY,
    SYNTHETIC_LOADING_ACTIVITY,
    SYNTHETIC_PACKAGE,
    synthetic_catalog,
    synthetic_chat_entry,
    synthetic_chat_xml,
    synthetic_frame,
    synthetic_job_detail_xml,
    synthetic_sequence_file,
    synthetic_unknown_page_xml,
)
from workflows.boss.inbox_verify import _history_complete_messages


class ReplayLabelContractTests(unittest.TestCase):
    """用纯合成元数据验证严格标签准入规则。"""

    def test_strict_label_requires_review_for_screened_frames(self) -> None:
        """只接受 confirmed 与带抽检通过标记的 llm_screened。"""
        cases = (
            ({"label_confidence": "confirmed"}, True),
            ({"label_confidence": "llm_screened", "llm_screened_audit_passed": True}, True),
            ({"label_confidence": "llm_screened"}, False),
            ({"label_confidence": "inferred"}, False),
            ({"label_confidence": "future_value"}, False),
        )
        for frame, expected in cases:
            with self.subTest(frame=frame):
                self.assertIs(strict_label(frame), expected)


@unittest.skipUnless(HAS_CATALOG, "local replay catalog unavailable")
class PageReplayTests(unittest.TestCase):
    """验证严格标签、弱标签和解析失败帧的页面分类合同。"""

    @classmethod
    def setUpClass(cls) -> None:
        """加载一次已校验的本机 catalog，并汇总标签级别。"""
        cls.frames = load_frames()
        cls.counts = Counter(frame["label_confidence"] for _, frame in cls.frames)
        cls.counts.update({"other": sum(frame["page_type"] == "other" for _, frame in cls.frames)})

    def test_strict_labels_match_page_type(self) -> None:
        """对严格标签帧按可用的受控前台来源断言页面类别。"""
        strict = [
            (run, frame) for run, frame in self.frames
            if strict_label(frame)
        ]
        package_only_count = 0
        for _, frame in strict:
            foreground = frame["foreground"]
            if (
                foreground is not None
                and foreground.get("package")
                and foreground.get("activity")
            ):
                package, activity = foreground["package"], foreground["activity"]
            elif frame.get("llm_screened_classifier_input") == "package_only":
                package, activity = BOSS_PACKAGE, None
                package_only_count += 1
            else:
                self.fail(f"{frame['frame_id']} category=page reason=foreground_missing")
            page = _classify_ui(
                package, activity, xml_for(frame)
            )
            expected = {
                "messages": PageKind.MESSAGES,
                "detail": PageKind.JOB_DETAIL,
                "chat": PageKind.CHAT,
                "dialog": PageKind.DIALOG,
            }.get(frame["page_type"])
            if expected is not None:
                self.assertIs(page.kind, expected, f"{frame['frame_id']} category=page reason=label_mismatch")
        catalog_package_only = sum(
            1 for _, frame in self.frames
            if strict_label(frame)
            and frame.get("llm_screened_classifier_input") == "package_only"
        )
        if catalog_package_only:
            self.assertGreaterEqual(
                package_only_count,
                1,
                "category=page reason=package_only_coverage_missing",
            )

    def test_inferred_and_other_only_require_page_state(self) -> None:
        """弱标签和 other 只验证返回结构，不把 catalog 猜测升级为期望。"""
        for _, frame in self.frames:
            if frame["pair_status"] == "parse_failed":
                continue
            foreground = frame["foreground"] or {
                "package": "com.hpbr.bosszhipin", "activity": None,
            }
            page = _classify_ui(
                foreground["package"], foreground["activity"], xml_for(frame)
            )
            self.assertIsInstance(
                page, PageState,
                f"{frame['frame_id']} category={frame['page_type']} reason=page_state_type",
            )

    def test_parse_failed_boss_frames_remain_negative_examples(self) -> None:
        """提供 BOSS 前台信息的损坏 XML 必须维持 invalid UI hierarchy 异常合同。"""
        checked = 0
        for _, frame in self.frames:
            if frame["pair_status"] != "parse_failed":
                continue
            foreground = frame["foreground"]
            if foreground is None or foreground["package"] != "com.hpbr.bosszhipin":
                continue
            checked += 1
            with self.assertRaisesRegex(ValueError, "^invalid UI hierarchy$"):
                _classify_ui(foreground["package"], foreground["activity"], xml_for(frame))
        self.assertEqual(checked, 2, "category=parse_failed reason=negative_example_count")

    def test_dialog_and_inline_card_are_opposed(self) -> None:
        """真实弹窗资源与消息卡片内部同名控件必须得到相反判定。"""
        dialog = ET.fromstring(
            '<hierarchy><node resource-id="app:id/dialog_container" /></hierarchy>'
        )
        inline = ET.fromstring(
            '<hierarchy><node resource-id="app:id/ll_card_view">'
            '<node resource-id="app:id/dialog_button" /></node></hierarchy>'
        )
        self.assertTrue(dialog_roots(dialog), "category=dialog reason=modal_not_detected")
        self.assertFalse(dialog_roots(inline), "category=inline_card reason=misclassified_as_modal")
        self.assertIs(_classify_ui("com.hpbr.bosszhipin", None, ET.tostring(dialog, encoding="unicode")).kind,
                      PageKind.DIALOG)
        self.assertIsNot(_classify_ui("com.hpbr.bosszhipin", "ChatRoomActivity", ET.tostring(inline, encoding="unicode")).kind,
                         PageKind.DIALOG)


class SyntheticPageStructureReplayTests(unittest.TestCase):
    """用纯合成结构帧验证聊天几何、通用字段、建议层、内嵌卡与瞬态页分类。"""

    _CHAT_PAGE = PageState(PageKind.CHAT, SYNTHETIC_PACKAGE, SYNTHETIC_CHAT_ACTIVITY)
    _EXTERNAL_IO_TARGETS = (
        "subprocess.Popen", "socket.socket", "socket.create_connection", "socket.getaddrinfo",
    )

    def _chat_view(self, messages: tuple[str, ...], **kwargs: object):
        """解析纯合成聊天 XML 为当前视口模型。"""
        xml = synthetic_chat_xml(messages=messages, **kwargs)
        return _view_from_xml(self._CHAT_PAGE, xml, None)

    def test_chat_viewport_keeps_clipped_boundaries_and_empty_fragments(self) -> None:
        """首尾裁切、系统/日期、未知方向卡片与空残片按现有解析模型处理。"""
        clipped = self._chat_view((
            synthetic_chat_entry(
                "inbound", message_id="clip-top", text="合成顶部裁切", bounds=(0, 20, 280, 100),
            ),
            synthetic_chat_entry(
                "date", text="12-25 08:40 合成日期分隔", bounds=(10, 110, 290, 150),
            ),
            synthetic_chat_entry(
                "unknown_card", message_id="unknown-card", text="合成未知方向卡片",
                bounds=(10, 165, 290, 225),
            ),
            synthetic_chat_entry(
                "card", message_id="top-action-card", text="已请求交换微信",
                bounds=(10, 235, 290, 295),
            ),
            synthetic_chat_entry(
                "outbound", message_id="clip-bottom", text="合成底部裁切回复",
                bounds=(10, 320, 280, 370),
            ),
        ))
        self.assertEqual([item.boundary_clipped for item in clipped.messages],
                         [True, False, False, False, True])
        self.assertEqual([item.direction for item in clipped.messages], [
            MessageDirection.INBOUND, MessageDirection.SYSTEM,
            MessageDirection.UNKNOWN, MessageDirection.OUTBOUND, MessageDirection.OUTBOUND,
        ])
        self.assertEqual([item.type for item in clipped.messages], [
            MessageType.TEXT, MessageType.TEXT, MessageType.CARD, MessageType.CARD,
            MessageType.TEXT,
        ])
        self.assertEqual([item.content for item in clipped.messages], [
            "合成顶部裁切", "12-25 08:40 合成日期分隔", "合成未知方向卡片",
            "已请求交换微信", "合成底部裁切回复",
        ])
        self.assertEqual(clipped.missing_or_truncated, ())
        self.assertTrue(clipped.latest_tail_visible)
        complete, problem = _history_complete_messages(clipped)
        self.assertIsNone(problem)
        self.assertEqual([item.message_id for item in complete], [
            None, "unknown-card", "top-action-card",
        ])

        fragments = self._chat_view((
            synthetic_chat_entry("empty_card", bounds=(10, 60, 290, 100)),
            synthetic_chat_entry(
                "inbound", message_id="in-1", text="合成正常入站", bounds=(10, 110, 290, 170),
            ),
            synthetic_chat_entry(
                "outbound", message_id="out-1", text="合成正常出站", bounds=(10, 190, 290, 250),
            ),
            synthetic_chat_entry("empty_card", bounds=(10, 270, 290, 320)),
        ))
        self.assertEqual([item.type for item in fragments.messages], [
            MessageType.CARD, MessageType.TEXT, MessageType.TEXT, MessageType.CARD,
        ])
        self.assertEqual([item.direction for item in fragments.messages], [
            MessageDirection.UNKNOWN, MessageDirection.INBOUND,
            MessageDirection.OUTBOUND, MessageDirection.UNKNOWN,
        ])
        self.assertEqual([item.content for item in fragments.messages], [
            None, "合成正常入站", "合成正常出站", None,
        ])
        self.assertFalse(any(item.boundary_clipped for item in fragments.messages))
        complete, problem = _history_complete_messages(fragments)
        self.assertIsNone(problem)
        self.assertEqual([item.message_id for item in complete], ["in-1", "out-1"])

    def test_chat_interior_clip_duplicate_id_and_missing_bounds(self) -> None:
        """内部裁切、重复平台 ID 拒绝历史拼接，缺失 bounds 仍可解析不标记裁切。"""
        interior = self._chat_view((
            synthetic_chat_entry(
                "inbound", message_id="m1", text="合成完整一", bounds=(10, 60, 290, 120),
            ),
            synthetic_chat_entry(
                "inbound", message_id="m2", text="合成内部裁切", bounds=(10, 140, 290, 360),
            ),
            synthetic_chat_entry(
                "outbound", message_id="m3", text="合成完整二", bounds=(10, 280, 290, 338),
            ),
        ))
        self.assertFalse(any(item.boundary_clipped for item in interior.messages))
        self.assertEqual(interior.missing_or_truncated, ("message_geometry_clipped",))
        self.assertEqual(
            _history_complete_messages(interior), (None, "history_view_incomplete"),
        )

        duplicate = self._chat_view((
            synthetic_chat_entry(
                "inbound", message_id="dup-1", text="合成重复一", bounds=(10, 60, 290, 120),
            ),
            synthetic_chat_entry(
                "inbound", message_id="dup-1", text="合成重复二", bounds=(10, 140, 290, 200),
            ),
        ))
        self.assertEqual([item.message_id for item in duplicate.messages], ["dup-1", "dup-1"])
        self.assertEqual(
            _history_complete_messages(duplicate), (None, "history_identity_ambiguous"),
        )

        missing = self._chat_view((
            synthetic_chat_entry("inbound", message_id="no-bounds", text="合成缺少边界消息"),
            synthetic_chat_entry(
                "outbound", message_id="with-bounds", text="合成正常回复",
                bounds=(10, 150, 290, 210),
            ),
        ))
        self.assertIsNone(missing.messages[0].bounds)
        self.assertFalse(any(item.boundary_clipped for item in missing.messages))
        self.assertEqual(missing.missing_or_truncated, ())
        complete, problem = _history_complete_messages(missing)
        self.assertIsNone(problem)
        self.assertEqual([item.message_id for item in complete], ["no-bounds", "with-bounds"])

    def test_generic_overlay_fields_are_not_suggestion_layer(self) -> None:
        """普通聊天/详情中的通用字段不构成建议层，也不改变页面类别。"""
        chat_xml = synthetic_chat_xml(generic_overlay_fields=True)
        detail_xml = synthetic_job_detail_xml(generic_overlay_fields=True)
        for xml in (chat_xml, detail_xml):
            self.assertTrue(
                all(f'resource-id="synthetic:id/{name}"' in xml
                    for name in ("tv_desc", "tv_reason", "btn_go", "iv_close")),
            )
        self.assertEqual(job_match_suggestion_dialog(ET.fromstring(chat_xml)).status, "absent")
        self.assertEqual(job_match_suggestion_dialog(ET.fromstring(detail_xml)).status, "absent")
        self.assertEqual(dialog_roots(ET.fromstring(chat_xml)), ())
        chat_page = _classify_ui(
            SYNTHETIC_PACKAGE, SYNTHETIC_CHAT_ACTIVITY, chat_xml,
            boss_package=SYNTHETIC_PACKAGE,
        )
        self.assertIs(chat_page.kind, PageKind.CHAT)
        self.assertNotIn("job_match_suggestion", chat_page.markers)
        detail_page = _classify_ui(
            SYNTHETIC_PACKAGE, SYNTHETIC_DETAIL_ACTIVITY, detail_xml,
            boss_package=SYNTHETIC_PACKAGE,
        )
        self.assertIs(detail_page.kind, PageKind.JOB_DETAIL)
        self.assertEqual(detail_page.markers, ("job_pager_activity",))

    def test_real_cl_match_sheet_suggestion_layer_is_recognized(self) -> None:
        """真正 cl_match_sheet 建议层给出唯一关闭目标，并区分缺失关闭与标题不符。"""
        detail_xml = synthetic_job_detail_xml(suggestion_layer=True)
        dialog = job_match_suggestion_dialog(ET.fromstring(detail_xml))
        self.assertEqual(dialog.status, "ready")
        self.assertEqual(dialog.close_bounds, (240, 200, 280, 240))
        page = _classify_ui(
            SYNTHETIC_PACKAGE, SYNTHETIC_DETAIL_ACTIVITY, detail_xml,
            boss_package=SYNTHETIC_PACKAGE,
        )
        self.assertIs(page.kind, PageKind.JOB_DETAIL)
        self.assertIn("job_match_suggestion", page.markers)

        unrecognized_xml = synthetic_job_detail_xml(
            suggestion_layer=True, suggestion_title="合成其它提示",
        )
        unrecognized = job_match_suggestion_dialog(ET.fromstring(unrecognized_xml))
        self.assertEqual((unrecognized.status, unrecognized.reason), (
            "unrecognized", "title_mismatch",
        ))
        self.assertIn("job_match_suggestion_unrecognized", _classify_ui(
            SYNTHETIC_PACKAGE, SYNTHETIC_DETAIL_ACTIVITY, unrecognized_xml,
            boss_package=SYNTHETIC_PACKAGE,
        ).markers)

        missing_close_xml = synthetic_job_detail_xml(
            suggestion_layer=True, include_suggestion_close=False,
        )
        missing_close = job_match_suggestion_dialog(ET.fromstring(missing_close_xml))
        self.assertEqual((missing_close.status, missing_close.reason), (
            "ambiguous", "close_missing",
        ))

    def test_inline_attachment_request_is_not_modal_dialog(self) -> None:
        """内嵌附件请求卡唯一可点击同意可定位，且不把卡片按钮当模态弹窗。"""
        chat_xml = synthetic_chat_xml(inline_attachment=True)
        self.assertEqual(dialog_roots(ET.fromstring(chat_xml)), ())
        page = _classify_ui(
            SYNTHETIC_PACKAGE, SYNTHETIC_CHAT_ACTIVITY, chat_xml,
            boss_package=SYNTHETIC_PACKAGE,
        )
        self.assertIs(page.kind, PageKind.CHAT)
        target = shortcuts.inline_attachment_consent_target(chat_xml)
        self.assertEqual(target.status, "ready")
        self.assertEqual(target.consent_bounds, (155, 135, 280, 190))
        self.assertNotEqual(target.consent_bounds, (20, 135, 145, 190))
        cases = (
            ({"inline_attachment_duplicate_title": True}, "ambiguous", "title_not_unique"),
            ({"inline_attachment_duplicate_consent": True}, "ambiguous", "consent_not_unique"),
            ({"inline_attachment_clickable": False}, "unavailable", "consent_not_clickable"),
            ({"inline_attachment_title": False}, "absent", None),
        )
        for overrides, status, reason in cases:
            with self.subTest(status=status, reason=reason):
                variant = shortcuts.inline_attachment_consent_target(
                    synthetic_chat_xml(inline_attachment=True, **overrides),
                )
                self.assertEqual((variant.status, variant.reason), (status, reason))

    def test_transient_unknown_then_chat_page_via_virtual_read_transition(self) -> None:
        """合成未知页首次读取后按显式只读转移推进到目标聊天页，不派发写操作。"""
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            root = Path(temp)
            frames = (
                synthetic_frame(
                    "unknown-page", synthetic_unknown_page_xml(),
                    package=SYNTHETIC_PACKAGE, activity=SYNTHETIC_LOADING_ACTIVITY,
                    page_type="other",
                ),
                synthetic_frame(
                    "chat-page", synthetic_chat_xml(),
                    package=SYNTHETIC_PACKAGE, activity=SYNTHETIC_CHAT_ACTIVITY,
                    page_type="chat",
                ),
            )
            catalog_path = synthetic_catalog(root, frames)
            loaded_frames = load_catalog(catalog_path, root)["runs"][0]["frames"]
            sequence = load_sequence(
                synthetic_sequence_file(root, ("unknown-page", "chat-page"), ()),
                loaded_frames,
            )
            trace = TraceContext.create("synthetic-transient-page", log_dir=root / "logs")
            device = ReplayDevice(
                loaded_frames[0], root, trace=trace, sequence=sequence,
                allow_virtual_transitions=True,
                read_transitions={"unknown-page": "chat-page"},
            )
            guards = [
                stack.enter_context(patch(target, side_effect=AssertionError("external_io")))
                for target in self._EXTERNAL_IO_TARGETS
            ]
            with patch.object(navigation, "_PAGE_POLL_INTERVAL_S", 0.001):
                page = BossActions(device, boss_package=SYNTHETIC_PACKAGE).enter_app(
                    timeout_s=2.0,
                )
            for guard in guards:
                guard.assert_not_called()
        self.assertIs(page.kind, PageKind.CHAT)
        self.assertEqual(page.package, SYNTHETIC_PACKAGE)
        self.assertEqual(page.activity, SYNTHETIC_CHAT_ACTIVITY)
        self.assertEqual(device.frame["frame_id"], "chat-page")
        self.assertEqual(device.calls.count("dump_ui"), 2)
        self.assertEqual(device.calls.count("get_foreground_app"), 2)
        self.assertEqual(device.virtual_calls, [])
        self.assertEqual(device.virtual_read_calls, [{
            "from_frame": "unknown-page", "to_frame": "chat-page", "operation": "dump_ui",
        }])


if __name__ == "__main__":
    unittest.main()
