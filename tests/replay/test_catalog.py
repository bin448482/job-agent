"""Validate replay catalog loading and synthetic producer scans."""

from __future__ import annotations

import json
import struct
import tempfile
import unittest
from pathlib import Path

from tests.replay.build_catalog import build_catalog
from tests.replay.catalog import CATALOG_VERSION, CatalogError, catalog_usable, load_catalog
from tests.replay.labels import strict_label
from tests.replay.sequence import SequenceError, load_sequence, validate_sequence
from tests.replay.sequence_fixtures import (
    SYNTHETIC_CHAT_ACTIVITY,
    SYNTHETIC_DETAIL_ACTIVITY,
    SYNTHETIC_PACKAGE,
    synthetic_catalog,
    synthetic_chat_xml,
    synthetic_frame,
    synthetic_job_detail_xml,
    synthetic_sequence,
    synthetic_sequence_file,
)


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
LOCAL_CORPUS = REPOSITORY_ROOT / "data" / "acceptance"
HAS_LOCAL_CORPUS = LOCAL_CORPUS.is_dir() and any(LOCAL_CORPUS.rglob("*.xml"))


def _write_png(path: Path, width: int = 20, height: int = 30) -> None:
    """Write a minimal PNG header for dimension-only builder tests."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + struct.pack(">II", width, height))


def _valid_catalog(root: Path) -> dict[str, object]:
    """Create one complete synthetic catalog entry below the temporary root."""
    (root / "frame.xml").write_text("<hierarchy />", encoding="utf-8")
    _write_png(root / "frame.png")
    return {
        "version": CATALOG_VERSION,
        "runs": [{
            "run_id": "run-a", "scenario": "new_jobs", "source_dir": ".",
            "producer": "b1_open", "device_profile": {"width": 20, "height": 30},
            "frames": [{
                "frame_id": "frame-a", "seq": 1,
                "files": {"xml": "frame.xml", "xml_missing_reason": None,
                          "png": "frame.png", "png_missing_reason": None},
                "foreground": {"package": "synthetic", "activity": "synthetic"},
                "pair_status": "paired", "pair_id": "pair-a", "page_type": "other",
                "label_confidence": "inferred",
                "boundary": {"step_id": "step-a", "phase": "before",
                             "is_step_start": True, "is_step_end": False},
                "next_transition": None,
            }],
        }],
    }


class CatalogLoaderTests(unittest.TestCase):
    """Cover successful loading and required catalog rejection cases."""

    def setUp(self) -> None:
        """Create an isolated synthetic corpus for each loader case."""
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.catalog = _valid_catalog(self.root)

    def tearDown(self) -> None:
        """Remove the synthetic corpus after each case."""
        self.temp.cleanup()

    def _load(self, catalog: dict[str, object] | None = None) -> dict[str, object]:
        """Serialize a synthetic catalog and load it through public validation."""
        path = self.root / "catalog.json"
        path.write_text(json.dumps(catalog or self.catalog), encoding="utf-8")
        return load_catalog(path, self.root)

    def test_loads_valid_catalog(self) -> None:
        """Accept a complete paired frame with local files and metadata."""
        self.assertEqual(self._load()["version"], CATALOG_VERSION)

    def test_rejects_version_mismatch(self) -> None:
        """Reject catalogs from an unsupported schema version."""
        catalog = {**self.catalog, "version": CATALOG_VERSION + 1}
        with self.assertRaisesRegex(CatalogError, "version_mismatch"):
            self._load(catalog)

    def test_rejects_path_escape(self) -> None:
        """Reject an evidence path that escapes the corpus root."""
        catalog = json.loads(json.dumps(self.catalog))
        catalog["runs"][0]["frames"][0]["files"]["xml"] = "../outside.xml"
        with self.assertRaisesRegex(CatalogError, "path_outside_root"):
            self._load(catalog)

    def test_rejects_invalid_source_dir(self) -> None:
        """Reject source directories that escape, are absolute, or do not exist."""
        for source_dir, reason in (
            ("../outside", "path_outside_root"),
            (str(self.root / "frame.xml"), "path_outside_root"),
            ("absent-dir", "source_dir_missing"),
        ):
            with self.subTest(source_dir=source_dir):
                catalog = json.loads(json.dumps(self.catalog))
                catalog["runs"][0]["source_dir"] = source_dir
                with self.assertRaisesRegex(CatalogError, f"^{reason}$"):
                    self._load(catalog)

    def test_rejects_missing_file(self) -> None:
        """Reject a referenced evidence file that is absent locally."""
        catalog = json.loads(json.dumps(self.catalog))
        catalog["runs"][0]["frames"][0]["files"]["xml"] = "absent.xml"
        with self.assertRaisesRegex(CatalogError, "file_missing"):
            self._load(catalog)

    def test_rejects_missing_pair_metadata(self) -> None:
        """Reject paired files without an explicit pair identifier."""
        catalog = json.loads(json.dumps(self.catalog))
        del catalog["runs"][0]["frames"][0]["pair_id"]
        with self.assertRaisesRegex(CatalogError, "pair_metadata_missing"):
            self._load(catalog)

    def test_rejects_missing_file_reason(self) -> None:
        """Require a reason whenever a frame explicitly lacks a modality."""
        catalog = json.loads(json.dumps(self.catalog))
        catalog["runs"][0]["frames"][0]["files"]["png_missing_reason"] = None
        catalog["runs"][0]["frames"][0]["files"]["png"] = None
        with self.assertRaisesRegex(CatalogError, "missing_reason_required"):
            self._load(catalog)

    def test_catalog_usable_marks_incomplete_corpus_unavailable(self) -> None:
        """完整 catalog 可用；缺文件、缺目录、结构损坏或不可读时返回 False。"""
        path = self.root / "catalog.json"
        path.write_text(json.dumps(self.catalog), encoding="utf-8")
        self.assertTrue(catalog_usable(path, self.root))
        self.assertFalse(catalog_usable(self.root / "absent.json", self.root))
        self.assertFalse(catalog_usable(path, self.root / "absent"))
        (self.root / "frame.xml").unlink()
        self.assertFalse(catalog_usable(path, self.root))
        (self.root / "frame.xml").write_text("<hierarchy />", encoding="utf-8")
        invalid = json.loads(json.dumps(self.catalog))
        invalid["runs"][0]["frames"][0]["pair_status"] = []
        path.write_text(json.dumps(invalid), encoding="utf-8")
        self.assertFalse(catalog_usable(path, self.root))
        path.write_text("{broken", encoding="utf-8")
        self.assertFalse(catalog_usable(path, self.root))


class CatalogBuilderTests(unittest.TestCase):
    """Exercise producer-specific pairing using synthetic temporary evidence."""

    def test_maps_page_kind_and_falls_back_only_when_absent(self) -> None:
        """Map explicit device kinds before XML heuristics and validate catalog enums."""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / "catalog.json"
            (root / "before-ui.xml").write_text(
                '<hierarchy><node resource-id="synthetic:id/job_detail_title" />'
                '<node resource-id="synthetic:id/job_detail_company" /></hierarchy>',
                encoding="utf-8")
            _write_png(root / "before-screen.png")
            metadata = root / "before-foreground.json"
            for label, expected in (
                ("job_detail", "detail"), ("messages", "messages"), ("chat", "chat"),
                ("dialog", "dialog"), ("jobs", "other"), ("home", "other"),
                ("login", "other"), ("unknown", "other"), ("future_kind", "other"),
                (None, "other"), ([], "other"),
            ):
                with self.subTest(page_kind=label):
                    metadata.write_text(json.dumps({"page_kind": label}), encoding="utf-8")
                    report = build_catalog(root, output)
                    frame = load_catalog(output, root)["runs"][0]["frames"][0]
                    self.assertEqual(frame["page_type"], expected)
                    self.assertEqual(report["page_type"][expected], 1)
            for has_metadata in (True, False):
                with self.subTest(has_metadata=has_metadata):
                    if has_metadata:
                        metadata.write_text("{}", encoding="utf-8")
                    else:
                        metadata.unlink()
                    build_catalog(root, output)
                    frame = load_catalog(output, root)["runs"][0]["frames"][0]
                    self.assertEqual(frame["page_type"], "detail")

    def test_rebuild_preserves_only_labels_for_existing_frame_ids(self) -> None:
        """Retain labels, classifier provenance and audits without labeling newly found frames."""
        for confidence in ("inferred", "llm_screened", "confirmed"):
            with self.subTest(confidence=confidence), tempfile.TemporaryDirectory() as temp:
                root = Path(temp) / "acceptance"
                root.mkdir()
                output = Path(temp) / "catalog.json"
                (root / "op-attempt1-before.xml").write_text("<hierarchy />", encoding="utf-8")
                _write_png(root / "op-attempt1-before.png")
                (root / "op-attempt1.json").write_text(
                    json.dumps({"screen_size": [20, 30], "page_kind": "job_detail"}), encoding="utf-8")
                first_report = build_catalog(root, output)
                original = load_catalog(output, root)
                expected_frame = dict(original["runs"][0]["frames"][0])
                frame_id = expected_frame["frame_id"]
                labels = {
                    "label_confidence": confidence,
                    "llm_screened_model_id": "synthetic-model",
                    "llm_screened_prompt_version": "synthetic-v1",
                    "llm_screened_confidence": 0.98,
                    "llm_screened_reason_code": "synthetic_match",
                    "llm_screened_classifier_input": "package_only",
                    "llm_screened_audit_passed": True,
                    "llm_screened_audit_sample_size": 10,
                    "llm_screened_audit_error_count": 0,
                    "prescreen_attempted": False,
                    "confirmed_by": "synthetic-reviewer",
                    "audit_record": {"passed": True, "error_count": 0},
                    "llm_screened_audit_version": None,
                }
                old_frame = original["runs"][0]["frames"][0]
                old_frame.update(labels)
                old_frame.update({
                    "seq": 99, "page_type": "chat", "pair_id": "stale-pair",
                    "foreground": {"package": "stale", "activity": "stale"},
                    "boundary": {"step_id": "stale", "phase": "after",
                                 "is_step_start": False, "is_step_end": True},
                    "next_transition": "stale", "unusable_reason": "stale",
                    "unrelated_metadata": "discard",
                })
                original["runs"][0]["device_profile"] = {"width": 1, "height": 1}
                output.write_text(json.dumps(original), encoding="utf-8")

                report = build_catalog(root, output)
                rebuilt = load_catalog(output, root)
                self.assertEqual(rebuilt["runs"][0]["frames"][0], expected_frame | labels)
                self.assertEqual(rebuilt["runs"][0]["device_profile"], {"width": 20, "height": 30})
                self.assertEqual(report["carried_over_labels"], 1)
                self.assertIsNone(report["previous_catalog_ignored"])
                self.assertEqual(first_report["carried_over_labels"], 0)
                self.assertIsNone(first_report["previous_catalog_ignored"])

                (root / "op-attempt2-before.xml").write_text("<hierarchy />", encoding="utf-8")
                _write_png(root / "op-attempt2-before.png")
                report = build_catalog(root, output)
                frames = load_catalog(output, root)["runs"][0]["frames"]
                self.assertEqual(len(frames), 2)
                self.assertEqual(report["carried_over_labels"], 1)
                existing = next(frame for frame in frames if frame["frame_id"] == frame_id)
                added = next(frame for frame in frames if frame["frame_id"] != frame_id)
                self.assertEqual({key: existing[key] for key in labels}, labels)
                self.assertEqual(added["label_confidence"], "inferred")
                self.assertTrue(set(labels).isdisjoint(set(added) - {"label_confidence"}))

    def test_rebuild_ignores_unreadable_or_invalid_previous_catalog(self) -> None:
        """Discard all old labels on failed loader validation and report a safe reason."""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / "catalog.json"
            (root / "op-attempt1-before.xml").write_text("<hierarchy />", encoding="utf-8")
            _write_png(root / "op-attempt1-before.png")
            build_catalog(root, output)
            previous = load_catalog(output, root)
            frame = previous["runs"][0]["frames"][0]
            frame.update({"label_confidence": "confirmed", "prescreen_attempted": True})
            invalid_label = json.loads(json.dumps(previous))
            invalid_label["runs"][0]["frames"][0]["label_confidence"] = "invalid"
            invalid_path = json.loads(json.dumps(previous))
            invalid_path["runs"][0]["frames"][0]["files"]["xml"] = "../outside.xml"
            invalid_type = json.loads(json.dumps(previous))
            invalid_type["runs"][0]["frames"][0]["pair_status"] = []
            for content, reason in (
                (b"{broken", "catalog_unreadable"),
                (b"\xff", "UnicodeDecodeError"),
                (json.dumps(invalid_label).encode(), "label_confidence_invalid"),
                (json.dumps(invalid_path).encode(), "path_outside_root"),
                (json.dumps(invalid_type).encode(), "TypeError"),
            ):
                with self.subTest(reason=reason):
                    output.write_bytes(content)
                    report = build_catalog(root, output)
                    rebuilt = load_catalog(output, root)["runs"][0]["frames"][0]
                    self.assertEqual(rebuilt["label_confidence"], "inferred")
                    self.assertNotIn("prescreen_attempted", rebuilt)
                    self.assertEqual(report["carried_over_labels"], 0)
                    self.assertEqual(report["previous_catalog_ignored"], reason)

    def test_builds_synthetic_producer_samples(self) -> None:
        """Build explicit B1, cleanup, and unread pairs without real evidence."""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "acceptance"
            output = Path(temp) / "analysis" / "catalog.json"
            b1 = root / "jobs"
            cleanup = root / "cleanup"
            unread = root / "unread" / "01-stage"
            for directory in (b1, cleanup, unread):
                directory.mkdir(parents=True)
            (b1 / "op-attempt1-before.xml").write_text("<hierarchy />", encoding="utf-8")
            _write_png(b1 / "op-attempt1-before.png")
            (b1 / "op-attempt1.json").write_text(
                json.dumps({"screen_size": [20, 30], "page_kind": "job_detail"}), encoding="utf-8")
            (cleanup / "before-ui.xml").write_text("<hierarchy />", encoding="utf-8")
            _write_png(cleanup / "before-screen.png")
            (cleanup / "before-foreground.json").write_text(
                json.dumps({"package": "synthetic", "activity": "synthetic", "page_kind": "messages"}),
                encoding="utf-8")
            (unread / "ui.xml").write_text(
                '<hierarchy><node resource-id="synthetic:id/filter_button" /></hierarchy>',
                encoding="utf-8")
            _write_png(unread / "screen.png")
            (unread / "foreground.txt").write_text(
                "topResumedActivity=ActivityRecord{synthetic u0 synthetic.package/.SyntheticActivity t1}",
                encoding="utf-8")
            (b1 / "broken-attempt2-before.xml").write_text("<hierarchy", encoding="utf-8")
            _write_png(b1 / "broken-attempt2-before.png")
            (b1 / "broken-attempt2.json").write_text(
                json.dumps({"screen_size": [20, 30]}), encoding="utf-8")
            (root / "unclassified.xml").write_text("<hierarchy />", encoding="utf-8")
            (root / "unclassified-broken.xml").write_text("<hierarchy", encoding="utf-8")

            report = build_catalog(root, output)
            result = load_catalog(output, root)
            self.assertEqual(len(result["runs"]), 3)
            self.assertEqual(report["frames"], 4)
            self.assertEqual(report["pair_status"], {
                "paired": 3, "xml_only": 0, "png_only": 0, "parse_failed": 1,
            })
            self.assertEqual(report["dimension_missing_or_conflict"], 2)
            self.assertEqual(report["total_xml_scanned"], 6)
            self.assertEqual(report["xml_in_frames"] + report["unmatched_xml"], 6)
            self.assertEqual(report["unmatched_reasons"]["no_producer_template"], 2)
            self.assertEqual(report["parse_failed"], 2)
            self.assertEqual(report["parse_failed_in_frames"], 1)
            self.assertEqual(report["parse_failed_unmatched"], 1)
            self.assertEqual(report["page_type"]["messages"], 1)
            self.assertEqual(report["page_type"]["detail"], 1)
            self.assertEqual(report["page_type"]["filter"], 0)
            self.assertEqual(report["page_type"]["other"], 2)
            self.assertEqual(report["producer_coverage"]["cleanup_delete"]["foreground_present"], 1)
            self.assertEqual(report["producer_coverage"]["unread_visual"]["foreground_present"], 1)
            self.assertEqual(report["producer_coverage"]["b1_open"]["foreground_missing"], 2)
            self.assertEqual(report["producer_coverage"]["b1_open"]["screen_size_present"], 2)
            unread_run = next(run for run in result["runs"] if run["producer"] == "unread_visual")
            self.assertEqual(unread_run["frames"][0]["foreground"], {
                "package": "synthetic.package", "activity": ".SyntheticActivity",
            })

    def test_builds_orphan_and_xml_only_frames_with_nested_foreground(self) -> None:
        """Pair orphan PNGs and XML-only frames across producers without guessing metadata."""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "acceptance"
            output = Path(temp) / "analysis" / "catalog.json"
            b1 = root / "jobs"
            cleanup = root / "cleanup"
            unread_parent = root / "unread" / "01-parent"
            unread = unread_parent / "02-stage"
            for directory in (b1, cleanup, unread):
                directory.mkdir(parents=True)
            _write_png(b1 / "orphan-attempt1-before.png")
            (b1 / "orphan-attempt1.json").write_text(
                json.dumps({"screen_size": [20, 30]}), encoding="utf-8")
            (b1 / "only-attempt1-after.xml").write_text("<hierarchy />", encoding="utf-8")
            _write_png(cleanup / "orphan-screen.png")
            (cleanup / "orphan.json").write_text(
                json.dumps({"screen_size": [20, 30]}), encoding="utf-8")
            (unread_parent / "foreground.txt").write_text(
                "topResumedActivity=ActivityRecord{synthetic u0 synthetic.package/.NestedActivity t1}",
                encoding="utf-8")
            _write_png(unread / "screen.png")

            report = build_catalog(root, output)
            result = load_catalog(output, root)
            self.assertEqual(len(result["runs"]), 3)
            self.assertEqual(report["frames"], 4)
            self.assertEqual(report["pair_status"], {
                "paired": 0, "xml_only": 1, "png_only": 3, "parse_failed": 0,
            })
            self.assertEqual(report["foreground_missing"], 3)
            self.assertEqual(report["dimension_missing_or_conflict"], 2)
            self.assertEqual(report["producer_coverage"]["b1_open"]["frames"], 2)
            self.assertEqual(report["producer_coverage"]["b1_open"]["screen_size_present"], 0)
            self.assertEqual(report["producer_coverage"]["cleanup_delete"]["frames"], 1)
            self.assertEqual(report["producer_coverage"]["unread_visual"]["foreground_present"], 1)
            frames = [frame for run in result["runs"] for frame in run["frames"]]
            self.assertTrue(all(frame["pair_id"] is None for frame in frames))
            b1_xml_only = next(
                frame for frame in frames
                if frame["files"]["xml"] and frame["files"]["xml"].endswith("only-attempt1-after.xml")
            )
            self.assertEqual(b1_xml_only["pair_status"], "xml_only")
            self.assertIsNone(b1_xml_only["files"]["png"])
            self.assertEqual(b1_xml_only["files"]["png_missing_reason"], "not_present")
            self.assertEqual(b1_xml_only["unusable_reason"], "metadata_missing")
            unread_frame = next(
                frame for frame in frames
                if frame["files"]["png"] and frame["files"]["png"].endswith("02-stage/screen.png")
            )
            self.assertEqual(unread_frame["pair_status"], "png_only")
            self.assertIsNone(unread_frame["files"]["xml"])
            self.assertEqual(unread_frame["files"]["xml_missing_reason"], "not_present")
            self.assertEqual(unread_frame["foreground"], {
                "package": "synthetic.package", "activity": ".NestedActivity",
            })


class SequenceLoaderTests(unittest.TestCase):
    """用独立合成帧验证序列引用、顺序及不含正文的转移签名。"""

    def setUp(self) -> None:
        """建立纯合成九帧及序列描述，不访问 data。"""
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.frames, self.sequence = synthetic_sequence(self.root)

    def test_load_sequence_preserves_catalog_v1(self) -> None:
        """序列独立版本加载成功，现有 catalog v1 无需迁移且接受合成帧。"""
        catalog = _valid_catalog(self.root)
        catalog["runs"][0]["frames"] = self.frames
        catalog_path = self.root / "catalog.json"
        catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
        loaded_frames = load_catalog(catalog_path, self.root)["runs"][0]["frames"]
        path = self.root / "sequence.json"
        path.write_text(json.dumps(self.sequence), encoding="utf-8")
        result = load_sequence(path, loaded_frames)
        self.assertEqual(CATALOG_VERSION, 1)
        self.assertEqual(result.frame_ids, tuple(frame["frame_id"] for frame in self.frames))
        self.assertEqual(len(result.transitions), 8)
        self.assertEqual(result.frames[result.frame_ids[-1]], self.frames[-1])

    def test_invalid_sequence_has_explicit_errors(self) -> None:
        """拒绝缺失顺序、无效帧引用、越界目标和含正文或歧义的签名。"""
        cases = (
            ("version", 2, "sequence_version_mismatch"),
            ("version", True, "sequence_version_mismatch"),
            ("version", 1.0, "sequence_version_mismatch"),
            ("frame_ids", None, "sequence_order_missing"),
            ("frame_ids", [], "sequence_order_missing"),
            ("frame_ids", ["synthetic-0", "synthetic-0"], "sequence_order_duplicate"),
            ("frame_ids", ["absent"], "sequence_frame_missing"),
            ("transitions", None, "sequence_transitions_invalid"),
            ("text", "synthetic-body", "sequence_fields_invalid"),
        )
        for field, value, reason in cases:
            with self.subTest(reason=reason, value=value):
                data = {**self.sequence, field: value}
                with self.assertRaisesRegex(SequenceError, f"^{reason}$"):
                    validate_sequence(data, self.frames)
        row = self.sequence["transitions"][0]
        bad_rows = (
            ({**row, "from_frame": "absent"}, "sequence_transition_source_outside"),
            ({**row, "to_frame": "absent"}, "sequence_transition_target_outside"),
            ({**row, "to_frame": []}, "sequence_transition_target_outside"),
            ({**row, "signature": {"operation": "tap", "target": "synthetic-body"}},
             "sequence_signature_invalid"),
            ({**row, "signature": {**row["signature"], "text": "synthetic-body"}},
             "sequence_signature_invalid"),
            ({**row, "signature": {**row["signature"], "parameter": []}},
             "sequence_signature_invalid"),
            ({**row, "signature": {**row["signature"], "operation": []}},
             "sequence_signature_invalid"),
        )
        for bad_row, reason in bad_rows:
            with self.subTest(reason=reason, row=bad_row):
                with self.assertRaisesRegex(SequenceError, f"^{reason}$"):
                    validate_sequence({**self.sequence, "transitions": [bad_row]}, self.frames)
        with self.assertRaisesRegex(SequenceError, "^sequence_transition_duplicate$"):
            validate_sequence({**self.sequence, "transitions": [row, row]}, self.frames)
        with self.assertRaisesRegex(SequenceError, "^sequence_transition_target_outside$"):
            validate_sequence({**self.sequence, "frame_ids": ["synthetic-0"]}, self.frames)
        with self.assertRaisesRegex(SequenceError, "^sequence_frame_id_invalid$"):
            validate_sequence(self.sequence, [*self.frames, self.frames[0]])
        with self.assertRaisesRegex(SequenceError, "^sequence_frames_invalid$"):
            validate_sequence(self.sequence, None)

    def test_unreadable_sequence_has_fixed_error(self) -> None:
        """丢失文件、损坏 JSON 与无效 UTF-8 均返回不含原文的加载错误。"""
        path = self.root / "sequence.json"
        with self.assertRaisesRegex(SequenceError, "^sequence_unreadable$"):
            load_sequence(path, self.frames)
        for content in (b"{broken", b"\xff"):
            with self.subTest(content=content):
                path.write_bytes(content)
                with self.assertRaisesRegex(SequenceError, "^sequence_unreadable$"):
                    load_sequence(path, self.frames)


class SyntheticStructureCatalogTests(unittest.TestCase):
    """Cover self-contained synthetic structure frames, catalog metadata and sequence files."""

    def setUp(self) -> None:
        """Create an isolated temporary directory for synthetic structure fixtures."""
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.chat_xml = synthetic_chat_xml()
        self.detail_xml = synthetic_job_detail_xml()
        self.frames = (
            synthetic_frame(
                "chat-structure", self.chat_xml, package=SYNTHETIC_PACKAGE,
                activity=SYNTHETIC_CHAT_ACTIVITY, page_type="chat",
                label_confidence="confirmed",
            ),
            synthetic_frame(
                "detail-structure", self.detail_xml, package=SYNTHETIC_PACKAGE,
                activity=SYNTHETIC_DETAIL_ACTIVITY, page_type="detail",
                label_confidence="confirmed",
            ),
        )

    def test_synthetic_structure_catalog_is_valid_with_strict_labels(self) -> None:
        """Generated catalog v1 passes loader validation with confirmed strict frames."""
        path = synthetic_catalog(
            self.root, self.frames, run_id="synthetic-w5",
            scenario="w5_structure", device_profile={"width": 300, "height": 450},
        )
        self.assertTrue(catalog_usable(path, self.root))
        catalog = load_catalog(path, self.root)
        self.assertEqual(catalog["version"], CATALOG_VERSION)
        self.assertEqual(len(catalog["runs"]), 1)
        run = catalog["runs"][0]
        self.assertEqual(run["device_profile"], {"width": 300, "height": 450})
        self.assertEqual([frame["seq"] for frame in run["frames"]], [1, 2])
        for frame, expected_xml in zip(run["frames"], (self.chat_xml, self.detail_xml)):
            with self.subTest(frame_id=frame["frame_id"]):
                self.assertEqual(frame["pair_status"], "paired")
                self.assertEqual(frame["pair_id"], frame["frame_id"])
                self.assertEqual(frame["label_confidence"], "confirmed")
                self.assertTrue(strict_label(frame))
                self.assertEqual(frame["screen_size"], {"width": 300, "height": 450})
                self.assertTrue((self.root / frame["files"]["xml"]).is_file())
                self.assertTrue((self.root / frame["files"]["png"]).is_file())
                self.assertEqual(
                    (self.root / frame["files"]["xml"]).read_text(encoding="utf-8"),
                    expected_xml,
                )

    def test_synthetic_sequence_file_binds_structure_frames(self) -> None:
        """Synthetic sequence JSON validates against generated catalog frames."""
        synthetic_catalog(self.root, self.frames)
        loaded_frames = load_catalog(self.root / "catalog.json", self.root)["runs"][0]["frames"]
        path = synthetic_sequence_file(
            self.root,
            ("chat-structure", "detail-structure"),
            (
                ("chat-structure", "detail-structure", "tap", "middle_center", None),
                ("detail-structure", "chat-structure", "swipe", "middle_center", "down"),
            ),
        )
        sequence = load_sequence(path, loaded_frames)
        self.assertEqual(sequence.frame_ids, ("chat-structure", "detail-structure"))
        self.assertEqual(len(sequence.transitions), 2)
        self.assertEqual(
            sequence.frames[sequence.frame_ids[-1]]["frame_id"], "detail-structure",
        )


@unittest.skipUnless(HAS_LOCAL_CORPUS, "local corpus unavailable: no XML evidence")
class LocalCorpusBuildTests(unittest.TestCase):
    """Verify that the local corpus can be cataloged without printing paths."""

    def test_local_corpus_builds(self) -> None:
        """Build from available local corpus; stray XML without producer frames skips."""
        with tempfile.TemporaryDirectory() as temp:
            report = build_catalog(LOCAL_CORPUS, Path(temp) / "catalog.json")
            if report["frames"] == 0:
                self.skipTest("local_corpus_empty")
            self.assertGreater(report["frames"], 0)


if __name__ == "__main__":
    unittest.main()
