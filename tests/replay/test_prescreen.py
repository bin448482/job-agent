"""验证视觉预筛的三方标签、格式拒绝及审核状态不变量。"""

from __future__ import annotations

import unittest

from tests.replay.prescreen import apply_prediction, parse_prediction


class PrescreenContractTests(unittest.TestCase):
    """用纯合成字典验证预筛标签合同，不访问本机语料或网络。"""

    def test_three_way_match_marks_only_unreviewed_candidate(self) -> None:
        """结构、模型和代码分类器一致时标记 llm_screened 且审核状态为 False。"""
        frame = {"frame_id": "fixture-a", "page_type": "messages", "label_confidence": "inferred"}
        prediction = parse_prediction({
            "page_type": "messages", "confidence": "high", "reason_code": "message_list_structure",
        })
        matched, reasons = apply_prediction(frame, prediction, "messages", "synthetic-model")
        self.assertTrue(matched)
        self.assertEqual(reasons, ())
        self.assertEqual(frame["label_confidence"], "llm_screened")
        self.assertIs(frame["llm_screened_audit_passed"], False)

    def test_disagreement_keeps_inferred_label(self) -> None:
        """任一分类器与结构标签冲突时保留原 inferred 标签。"""
        frame = {"page_type": "other", "label_confidence": "inferred"}
        prediction = parse_prediction({
            "page_type": "messages", "confidence": "medium", "reason_code": "message_list_structure",
        })
        matched, reasons = apply_prediction(frame, prediction, "messages", "synthetic-model")
        self.assertFalse(matched)
        self.assertIn("structure_model_mismatch", reasons)
        self.assertEqual(frame["label_confidence"], "inferred")

    def test_extra_text_or_invalid_shape_is_rejected(self) -> None:
        """多余字段、缺字段和非对象结果一律返回格式拒绝。"""
        self.assertIsNone(parse_prediction({"page_type": "messages", "confidence": "high"}))
        self.assertIsNone(parse_prediction({
            "page_type": "messages", "confidence": "high", "reason_code": "message_list_structure",
            "name": "synthetic",
        }))
        self.assertIsNone(parse_prediction("extra text"))

    def test_predictions_never_set_audit_passed_true(self) -> None:
        """所有模型输出枚举路径都不能产生人工抽检通过状态。"""
        reason_codes = {
            "messages": "message_list_structure", "detail": "job_detail_structure",
            "chat": "chat_structure", "filter": "filter_structure",
            "dialog": "dialog_structure", "other": "no_recognizable_ui",
        }
        for page_type, reason_code in reason_codes.items():
            with self.subTest(page_type=page_type):
                prediction = parse_prediction({
                    "page_type": page_type, "confidence": "low", "reason_code": reason_code,
                })
                frame = {
                    "page_type": page_type, "label_confidence": "inferred",
                    "llm_screened_audit_passed": False,
                }
                if prediction is not None:
                    apply_prediction(frame, prediction, page_type, "synthetic-model")
                self.assertIs(frame["llm_screened_audit_passed"], False)


if __name__ == "__main__":
    unittest.main()
