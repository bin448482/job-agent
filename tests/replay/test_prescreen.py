"""验证视觉预筛的三方标签、格式拒绝及审核状态不变量。"""

from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from actions.boss.navigation import BOSS_PACKAGE
from tests.replay.prescreen import (
    PAGE_TYPES, _eligible_frames, apply_prediction, classifier_page_type, parse_prediction,
    main, promote_audited, run_prescreen, select_sample, write_audit_sheet,
)


class PrescreenContractTests(unittest.TestCase):
    """用纯合成字典验证预筛标签合同，不访问本机语料或网络。"""

    def test_three_way_match_marks_only_unreviewed_candidate(self) -> None:
        """结构、模型和代码分类器一致时标记 llm_screened 且审核状态为 False。"""
        frame = {"frame_id": "fixture-a", "page_type": "messages", "label_confidence": "inferred"}
        prediction = parse_prediction({
            "page_type": "messages", "confidence": "high", "reason_code": "message_list_structure",
        })
        matched, reasons = apply_prediction(frame, prediction, "messages", "synthetic-model", "foreground")
        self.assertTrue(matched)
        self.assertEqual(reasons, ())
        self.assertEqual(frame["label_confidence"], "llm_screened")
        self.assertIs(frame["llm_screened_audit_passed"], False)
        self.assertEqual(frame["llm_screened_classifier_input"], "foreground")

    def test_disagreement_keeps_inferred_label(self) -> None:
        """任一分类器与结构标签冲突时保留原 inferred 标签。"""
        frame = {"page_type": "other", "label_confidence": "inferred"}
        prediction = parse_prediction({
            "page_type": "messages", "confidence": "medium", "reason_code": "message_list_structure",
        })
        matched, reasons = apply_prediction(frame, prediction, "messages", "synthetic-model", "foreground")
        self.assertFalse(matched)
        self.assertIn("structure_model_mismatch", reasons)
        self.assertEqual(frame["label_confidence"], "inferred")
        self.assertNotIn("llm_screened_classifier_input", frame)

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
                    apply_prediction(frame, prediction, page_type, "synthetic-model", "foreground")
                self.assertIs(frame["llm_screened_audit_passed"], False)

    def test_candidates_and_sampling_cover_all_pages_with_controlled_package_only_input(self) -> None:
        """六类页面都参与分层抽样，缺前台仅允许 b1 详情且仍要求未尝试配对文件。"""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "frame.png").write_bytes(b"synthetic")
            (root / "frame.xml").write_text("<hierarchy />", encoding="utf-8")
            base = {
                "label_confidence": "inferred", "pair_status": "paired",
                "files": {"png": "frame.png", "xml": "frame.xml"},
                "foreground": {"package": BOSS_PACKAGE, "activity": "SyntheticActivity"},
            }
            frames = [
                {**base, "frame_id": f"{page_type}-{index}", "page_type": page_type}
                for page_type in sorted(PAGE_TYPES) for index in range(12)
            ]
            catalog = {"runs": [{"producer": "unread_visual", "frames": frames}]}
            eligible = _eligible_frames(catalog, root)
            self.assertEqual(len(eligible), 72)
            self.assertTrue(all(files["classifier_input"] == "foreground" for _, files in eligible))
            for limit in (1, 6, 40, 60):
                with self.subTest(limit=limit):
                    sampled = select_sample(eligible, limit)
                    self.assertEqual(len(sampled), limit)
                    self.assertEqual(len({frame["frame_id"] for frame, _ in sampled}), limit)
                    self.assertEqual(sampled, select_sample(list(reversed(eligible)), limit))
                    counts = [sum(frame["page_type"] == page for frame, _ in sampled) for page in PAGE_TYPES]
                    self.assertLessEqual(max(counts) - min(counts), 1)
                    if limit >= 6:
                        self.assertEqual({frame["page_type"] for frame, _ in sampled}, PAGE_TYPES)
            cases = [
                (producer, {**base, "page_type": page, "foreground": None},
                 producer == "b1_open" and page == "detail")
                for producer in ("b1_open", "cleanup_delete", "unread_visual")
                for page in sorted(PAGE_TYPES)
            ] + [
                ("b1_open", {**base, "page_type": "detail", **overrides}, False)
                for overrides in (
                    {"foreground": {"package": BOSS_PACKAGE}},
                    {"foreground": {"activity": "SyntheticActivity"}},
                    {"pair_status": "xml_only"},
                    {"files": {"png": "missing.png", "xml": "frame.xml"}},
                    {"files": {"png": "frame.png", "xml": "missing.xml"}},
                    {"label_confidence": "confirmed"},
                    {"prescreen_attempted": True},
                )
            ]
            for producer, frame, expected in cases:
                with self.subTest(producer=producer, page=frame["page_type"], expected=expected):
                    selected = _eligible_frames({"runs": [{"producer": producer, "frames": [frame]}]}, root)
                    self.assertEqual(bool(selected), expected)
                    if expected:
                        self.assertEqual(selected[0][1]["classifier_input"], "package_only")
                        self.assertEqual(selected[0][1]["package"], BOSS_PACKAGE)
                        self.assertIsNone(selected[0][1]["activity"])
            self.assertEqual(select_sample([], 40), [])

    def test_detail_prediction_records_actual_classifier_input_without_inventing_foreground(self) -> None:
        """b1 无前台详情与完整前台详情均可预筛，标签来源与分类器实参一致。"""
        for source in ("package_only", "foreground"):
            with self.subTest(source=source), tempfile.TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                (root / "frame.png").write_bytes(b"\x89PNG\r\n\x1a\nsynthetic")
                (root / "frame.xml").write_text(
                    '<hierarchy><node text="职位描述" /></hierarchy>', encoding="utf-8",
                )
                foreground = None if source == "package_only" else {
                    "package": BOSS_PACKAGE, "activity": "SyntheticActivity",
                }
                frame = {
                    "frame_id": "detail", "seq": 0, "page_type": "detail",
                    "label_confidence": "inferred", "pair_status": "paired", "pair_id": "pair",
                    "files": {"xml": "frame.xml", "png": "frame.png"}, "foreground": foreground,
                    "boundary": {"step_id": "step", "phase": "after",
                                 "is_step_start": False, "is_step_end": True},
                }
                catalog_path = root / "catalog.json"
                catalog_path.write_text(json.dumps({
                    "version": 1, "runs": [{"producer": "b1_open", "run_id": "run",
                    "scenario": "synthetic", "source_dir": ".", "frames": [frame]}],
                }), encoding="utf-8")

                def fake_transport(_url, _headers, _body, _timeout):
                    """仅返回合成详情分类，不访问网络。"""
                    content = json.dumps({
                        "page_type": "detail", "confidence": "high", "reason_code": "job_detail_structure",
                    })
                    return 200, json.dumps({"choices": [{"message": {"content": content}}]}).encode("utf-8")

                with patch("tests.replay.prescreen.classifier_page_type", wraps=classifier_page_type) as classifier:
                    report = run_prescreen(
                        catalog_path, root, root / "report.json", transport=fake_transport,
                        settings=SimpleNamespace(llm_base_url="https://synthetic.invalid/v1",
                            llm_api_key="synthetic", llm_model="synthetic-model", llm_timeout_s=1),
                    )
                self.assertEqual(classifier.call_args.args[:2], (
                    BOSS_PACKAGE, None if source == "package_only" else foreground["activity"],
                ))
                saved = json.loads(catalog_path.read_text(encoding="utf-8"))["runs"][0]["frames"][0]
                self.assertEqual(saved["label_confidence"], "llm_screened")
                self.assertEqual(saved["llm_screened_classifier_input"], source)
                self.assertIs(saved["llm_screened_audit_passed"], False)
                self.assertEqual(saved["foreground"], foreground)
                self.assertEqual(report["three_way_match_count"], 1)
                self.assertEqual(report["candidate_counts_by_classifier_input"][source], 1)
                self.assertEqual(report["candidate_counts_by_page_type"]["detail"], 1)
                self.assertEqual(report["sampled_counts_by_page_type"]["detail"], 1)
                self.assertNotIn(str(root), json.dumps(report))

    def test_run_prescreen_only_calls_model_for_inferred_frames(self) -> None:
        """仅调用未尝试的 inferred 帧，成功、拒绝或失败后续跑均不重复调用。"""
        scenarios = (
            "match", "disagreement", "probe_error", "later_error",
            "probe_format", "later_format", "probe_unreadable", "preflight_error",
        )
        for scenario in scenarios:
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as temp_dir:
                self._check_prescreen_retry_contract(Path(temp_dir), scenario)

    def test_audit_sheet_has_only_required_columns_chinese_types_sources_and_absolute_paths(self) -> None:
        """抽检清单只输出规定字段，并正确映射页面类别与 package_only 来源。"""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            catalog_path = self._audit_catalog(root, ("messages", "detail"))
            output = root / "audit.md"
            report = write_audit_sheet(catalog_path, root, output)
            content = output.read_text(encoding="utf-8")
            self.assertEqual(report, {
                "pending_audit_count": 2, "audit_sheet_row_count": 2, "status": "written",
            })
            self.assertEqual(content.splitlines()[0], "| 序号 | 截图绝对路径 | 中文页面类别 | 来源 |")
            self.assertIn(f"| 1 | {(root / '0.png').resolve()} | 消息列表 | foreground |", content)
            self.assertIn(f"| 2 | {(root / '1.png').resolve()} | 职位详情 | package_only |", content)
            self.assertEqual(len(content.splitlines()), 4)
            for forbidden in ("fixture-secret", "SyntheticActivity", "姓名", "公司"):
                self.assertNotIn(forbidden, content)

    def test_promotion_writes_audit_fields_without_changing_other_labels(self) -> None:
        """符合门槛时仅升格待审计帧并记录本次人工抽检参数。"""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            catalog_path = self._audit_catalog(root, ("messages", "detail"))
            report = promote_audited(catalog_path, root, 10, 0)
            self.assertEqual(report["promoted_count"], 2)
            saved = json.loads(catalog_path.read_text(encoding="utf-8"))["runs"][0]["frames"]
            self.assertEqual([frame["label_confidence"] for frame in saved], [
                "llm_screened", "llm_screened", "confirmed", "inferred",
            ])
            for frame in saved[:2]:
                self.assertIs(frame["llm_screened_audit_passed"], True)
                self.assertEqual(frame["llm_screened_audit_sample_size"], 10)
                self.assertEqual(frame["llm_screened_audit_error_count"], 0)
            self.assertEqual(saved[2]["label_confidence"], "confirmed")
            self.assertEqual(saved[3]["label_confidence"], "inferred")

    def test_promotion_rejections_leave_catalog_bytes_unchanged(self) -> None:
        """样本量不足、错误率超限以及同时违反时均不写 catalog。"""
        for sample_size, errors, expected in (
            (9, 0, "audit_sample_too_small"),
            (10, 1, "audit_error_rate_too_high"),
            (9, 1, "audit_sample_too_small"),
        ):
            with self.subTest(sample_size=sample_size, errors=errors), tempfile.TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                catalog_path = self._audit_catalog(root, ("messages", "detail"))
                before = catalog_path.read_bytes()
                report = promote_audited(catalog_path, root, sample_size, errors)
                self.assertEqual(report["error"], expected)
                self.assertEqual(catalog_path.read_bytes(), before)

    def test_promotion_rejects_non_integer_or_negative_counts(self) -> None:
        """抽检数量和错误数量必须是非负整数，拒绝时 catalog 字节不变。"""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            catalog_path = self._audit_catalog(root, ("messages",))
            before = catalog_path.read_bytes()
            for sample_size, errors in ((-1, 0), (10, -1), (True, 0), (10, 0.5)):
                with self.subTest(sample_size=sample_size, errors=errors):
                    with self.assertRaisesRegex(ValueError, "audit_numbers_invalid"):
                        promote_audited(catalog_path, root, sample_size, errors)
                    self.assertEqual(catalog_path.read_bytes(), before)

    def test_empty_audit_set_is_reported_without_catalog_change(self) -> None:
        """没有待审计帧时清单仍有表头，升格也不改 catalog。"""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            catalog_path = self._audit_catalog(root, ())
            before = catalog_path.read_bytes()
            sheet = root / "empty.md"
            self.assertEqual(write_audit_sheet(catalog_path, root, sheet)["status"], "zero_pending_audit")
            self.assertEqual(len(sheet.read_text(encoding="utf-8").splitlines()), 2)
            self.assertEqual(promote_audited(catalog_path, root, 0, 0), {
                "pending_audit_count": 0, "status": "zero_pending_audit",
            })
            self.assertEqual(catalog_path.read_bytes(), before)

    def test_offline_mode_with_limit_is_rejected_before_writing(self) -> None:
        """任一离线模式与显式 limit 同用时返回 mode_conflict 且不写清单。"""
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "sheet.md"
            with patch("sys.argv", ["prescreen", "--write-audit-sheet", str(output), "--limit", "1"]):
                with patch("builtins.print") as printer:
                    self.assertEqual(main(), 1)
            self.assertEqual(printer.call_args.args[0], '{"error": "mode_conflict"}')
            self.assertFalse(output.exists())

    def test_two_offline_modes_are_rejected_with_mode_conflict(self) -> None:
        """清单与升格模式不能同时执行，且不创建清单。"""
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "sheet.md"
            with patch("sys.argv", ["prescreen", "--write-audit-sheet", str(output), "--promote-audited"]):
                with patch("builtins.print") as printer:
                    self.assertEqual(main(), 1)
            self.assertEqual(printer.call_args.args[0], '{"error": "mode_conflict"}')
            self.assertFalse(output.exists())

    def _audit_catalog(self, root: Path, pending_types: tuple[str, ...]) -> Path:
        """创建带最小合成配对文件的 catalog，供审计 CLI 合同测试复用。"""
        frames = []
        for index, page_type in enumerate(pending_types):
            (root / f"{index}.png").write_bytes(b"synthetic png")
            (root / f"{index}.xml").write_text("<hierarchy />", encoding="utf-8")
            frames.append({
                "frame_id": f"fixture-secret-{index}", "seq": index,
                "pair_status": "paired", "pair_id": f"pair-{index}", "page_type": page_type,
                "label_confidence": "llm_screened", "llm_screened_audit_passed": False,
                "llm_screened_classifier_input": "package_only" if page_type == "detail" else "foreground",
                "files": {"png": f"{index}.png", "xml": f"{index}.xml"},
                "foreground": None if page_type == "detail" else {
                    "package": "synthetic.package", "activity": "SyntheticActivity",
                },
                "boundary": {"step_id": "synthetic", "phase": "after",
                             "is_step_start": False, "is_step_end": True},
            })
        for index, confidence in ((len(frames), "confirmed"), (len(frames) + 1, "inferred")):
            (root / f"{index}.png").write_bytes(b"synthetic png")
            (root / f"{index}.xml").write_text("<hierarchy />", encoding="utf-8")
            frames.append({
                "frame_id": f"other-{confidence}", "seq": index,
                "pair_status": "paired", "pair_id": f"pair-{index}", "page_type": "other",
                "label_confidence": confidence,
                "files": {"png": f"{index}.png", "xml": f"{index}.xml"},
                "foreground": {"package": "synthetic.package", "activity": "SyntheticActivity"},
                "boundary": {"step_id": "synthetic", "phase": "after",
                             "is_step_start": False, "is_step_end": True},
            })
        catalog_path = root / "catalog.json"
        catalog_path.write_text(json.dumps({
            "version": 1,
            "runs": [{"run_id": "synthetic-run", "scenario": "synthetic",
                      "producer": "unread_visual", "source_dir": ".", "frames": frames}],
        }), encoding="utf-8")
        return catalog_path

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
        self.assertEqual(report["candidate_counts_by_classifier_input"], {"foreground": 2, "package_only": 0})
        self.assertEqual(report["candidate_counts_by_page_type"]["other"], 2)
        self.assertEqual(report["sampled_counts_by_page_type"]["other"], 2)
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
