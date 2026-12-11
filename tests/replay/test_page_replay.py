"""对本机单帧语料执行脱敏的 BOSS 页面识别回放断言。"""

from __future__ import annotations

import unittest
import xml.etree.ElementTree as ET
from collections import Counter

from actions.boss.navigation import BOSS_PACKAGE, _classify_ui, dialog_roots
from actions.boss.types import PageKind, PageState
from tests.replay.jobs_fixtures import CATALOG_PATH, CORPUS_ROOT, load_frames, xml_for
from tests.replay.labels import strict_label


HAS_CATALOG = CATALOG_PATH.is_file() and CORPUS_ROOT.is_dir()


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


if __name__ == "__main__":
    unittest.main()
