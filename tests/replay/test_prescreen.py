"""验证视觉预筛的三方标签、格式拒绝及审核状态不变量。"""

from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from tests.replay.prescreen import apply_prediction, parse_prediction, run_prescreen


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

    def test_run_prescreen_only_calls_model_for_inferred_frames(self) -> None:
        """仅调用未尝试的 inferred 帧，成功、拒绝或失败后续跑均不重复调用。"""
        scenarios = (
            "match", "disagreement", "probe_error", "later_error",
            "probe_format", "later_format", "probe_unreadable", "preflight_error",
        )
        for scenario in scenarios:
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as temp_dir:
                self._check_prescreen_retry_contract(Path(temp_dir), scenario)

    def _check_prescreen_retry_contract(self, root: Path, scenario: str) -> None:
        """用合成 catalog 与计数 transport 核对标记持久化和第二批选帧。"""
        corpus_root = root / "corpus"
        source_dir = corpus_root / "source"
        source_dir.mkdir(parents=True)
        frames = []
        image_by_index = {}
        for index, confidence in enumerate(("inferred", "inferred", "llm_screened", "confirmed", "inferred")):
            image = b"\x89PNG\r\n\x1a\n" + str(index).encode("ascii")
            image_name = f"{index}.png"
            xml_name = f"{index}.xml"
            (source_dir / image_name).write_bytes(image)
            (source_dir / xml_name).write_text("<hierarchy />", encoding="utf-8")
            image_by_index[index] = image
            frames.append({
                "frame_id": f"fixture-{index}", "seq": index,
                "pair_status": "paired", "pair_id": f"pair-{index}",
                "page_type": "other", "label_confidence": confidence,
                "files": {"png": f"source/{image_name}", "xml": f"source/{xml_name}"},
                "foreground": {"package": "synthetic.package", "activity": "SyntheticActivity"},
                "boundary": {"step_id": "step", "phase": "before", "is_step_start": True,
                             "is_step_end": False},
            })
        frames[-1]["prescreen_attempted"] = True
        catalog_path = root / "catalog.json"
        catalog_path.write_text(json.dumps({
            "version": 1,
            "runs": [{"run_id": "run", "scenario": "synthetic", "producer": "b1_open",
                      "source_dir": "source", "frames": frames}],
        }), encoding="utf-8")
        calls = []

        def fake_transport(_url, _headers, body, _timeout):
            """记录合成图片调用，并模拟首帧探测或后续帧失败。"""
            calls.append(body)
            if scenario == "probe_error" or (scenario == "later_error" and len(calls) == 2):
                raise TimeoutError("synthetic")
            if scenario == "probe_format" or (scenario == "later_format" and len(calls) == 2):
                content = "invalid JSON"
            else:
                content = json.dumps({
                    "page_type": "messages" if scenario == "disagreement" else "other",
                    "confidence": "high",
                    "reason_code": "image_unreadable" if scenario == "probe_unreadable"
                    else "no_recognizable_ui",
                })
            response = {"choices": [{"message": {"content": content}}]}
            return 200, json.dumps(response).encode("utf-8")

        arguments = {
            "catalog_path": catalog_path, "corpus_root": corpus_root,
            "report_path": root / "report.json", "limit": 2,
            "settings": SimpleNamespace(
                llm_base_url="https://synthetic.invalid/v1", llm_api_key="synthetic",
                llm_model="" if scenario == "preflight_error" else "synthetic-model", llm_timeout_s=1,
            ),
            "transport": fake_transport,
        }
        report = run_prescreen(**arguments)
        first_calls = len(calls)
        expected_calls = 0 if scenario == "preflight_error" else 1 if scenario.startswith("probe_") else 2
        self.assertEqual(first_calls, expected_calls)
        self.assertEqual(report["candidate_count"], 2)
        attempted_ids = {
            frame["frame_id"] for frame in json.loads(catalog_path.read_text(encoding="utf-8"))["runs"][0]["frames"]
            if frame.get("prescreen_attempted") is True
        }
        expected_ids = {"fixture-4"} | {
            f"fixture-{index}" for index in (0, 1)
            if any(base64.b64encode(image_by_index[index]) in body for body in calls)
        }
        self.assertEqual(attempted_ids, expected_ids)
        for body in calls:
            for index in (2, 3, 4):
                self.assertNotIn(base64.b64encode(image_by_index[index]), body)

        if scenario == "disagreement":
            self.assertEqual(report["manual_review_fixture_ids"], ["fixture-0", "fixture-1"])
            self.assertEqual(report["automatic_pass_count"], 0)
        if scenario == "later_error":
            self.assertEqual(report["failure_count"], 1)
        if scenario == "later_format":
            self.assertEqual(report["rejected_format_count"], 1)
        second_report = run_prescreen(**arguments)
        remaining = 2 - first_calls
        self.assertEqual(second_report["candidate_count"], remaining)
        self.assertEqual(len(calls) - first_calls, 0 if scenario == "preflight_error" else remaining)
        for body in calls[first_calls:]:
            self.assertNotIn(body, calls[:first_calls])

if __name__ == "__main__":
    unittest.main()
