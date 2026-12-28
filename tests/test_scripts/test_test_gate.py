"""验证 scripts/test_gate.py 的 skip 清单加载与比较逻辑，不运行全量套件。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from scripts import test_gate


class SkipManifestComparisonTests(unittest.TestCase):
    """覆盖清单加载、子集/严格比较、未登记、原因变化与重复项。"""

    @staticmethod
    def _skip(test_id: str, reason: str) -> test_gate.SkippedTest:
        """构造仅含稳定测试 id 与固定原因的合成跳过记录。"""
        return test_gate.SkippedTest(test_id=test_id, reason=reason)

    def test_non_strict_allows_actual_subset_of_manifest(self) -> None:
        """非 strict 模式允许本机语料覆盖后实际 skip 少于清单。"""
        manifest = [
            self._skip("mod.A.test_one", "corpus_unavailable"),
            self._skip("mod.A.test_two", "local_corpus_empty"),
        ]
        comparison = test_gate.compare_skips([manifest[0]], manifest, strict=False)
        self.assertTrue(comparison.ok)
        self.assertEqual((manifest[1],), comparison.missing)
        self.assertEqual((), comparison.unregistered)
        self.assertEqual((), comparison.reason_mismatches)
        empty_comparison = test_gate.compare_skips([], manifest, strict=False)
        self.assertTrue(empty_comparison.ok)
        self.assertEqual(tuple(manifest), empty_comparison.missing)

    def test_strict_requires_exact_match(self) -> None:
        """strict 模式要求实际 skip 集合与清单精确相等。"""
        manifest = [
            self._skip("mod.A.test_one", "corpus_unavailable"),
            self._skip("mod.A.test_two", "local_corpus_empty"),
        ]
        exact = test_gate.compare_skips(manifest, manifest, strict=True)
        self.assertTrue(exact.ok)
        self.assertEqual((), exact.missing)
        subset = test_gate.compare_skips([manifest[0]], manifest, strict=True)
        self.assertFalse(subset.ok)
        self.assertEqual((manifest[1],), subset.missing)

    def test_unregistered_skip_fails_in_both_modes(self) -> None:
        """未登记 skip 在 strict 与非 strict 模式下都必须失败。"""
        manifest = [self._skip("mod.A.test_one", "corpus_unavailable")]
        extra = self._skip("mod.A.test_extra", "corpus_unavailable")
        for strict in (False, True):
            with self.subTest(strict=strict):
                comparison = test_gate.compare_skips(
                    [manifest[0], extra], manifest, strict=strict
                )
                self.assertFalse(comparison.ok)
                self.assertEqual((extra,), comparison.unregistered)

    def test_reason_change_fails_in_both_modes(self) -> None:
        """同一测试 id 的跳过原因变化时两种模式都必须失败。"""
        manifest = [self._skip("mod.A.test_one", "corpus_unavailable")]
        actual = [self._skip("mod.A.test_one", "local_corpus_empty")]
        for strict in (False, True):
            with self.subTest(strict=strict):
                comparison = test_gate.compare_skips(
                    actual, manifest, strict=strict
                )
                self.assertFalse(comparison.ok)
                self.assertEqual(1, len(comparison.reason_mismatches))
                mismatch = comparison.reason_mismatches[0]
                self.assertEqual("mod.A.test_one", mismatch.test_id)
                self.assertEqual("corpus_unavailable", mismatch.expected_reason)
                self.assertEqual("local_corpus_empty", mismatch.actual_reason)

    def test_duplicate_manifest_ids_are_rejected(self) -> None:
        """清单出现重复测试 id 时比较与加载都拒绝。"""
        duplicated = [
            self._skip("mod.A.test_one", "corpus_unavailable"),
            self._skip("mod.A.test_one", "local_corpus_empty"),
        ]
        with self.assertRaises(test_gate.ManifestError) as context:
            test_gate.compare_skips([], duplicated, strict=False)
        self.assertIn("mod.A.test_one", str(context.exception))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "expected_skips.json"
            path.write_text(
                json.dumps(
                    {
                        "skips": [
                            {"id": "mod.A.test_one", "reason": "corpus_unavailable"},
                            {"id": "mod.A.test_one", "reason": "local_corpus_empty"},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(test_gate.ManifestError):
                test_gate.load_manifest(path)

    def test_duplicate_actual_skips_fail(self) -> None:
        """实际结果中同一测试 id 重复跳过时门禁失败。"""
        manifest = [self._skip("mod.A.test_one", "corpus_unavailable")]
        comparison = test_gate.compare_skips(
            [manifest[0], manifest[0]], manifest, strict=False
        )
        self.assertFalse(comparison.ok)
        self.assertEqual(("mod.A.test_one",), comparison.duplicate_actual)

    def test_load_manifest_valid_file(self) -> None:
        """合法纯合成清单按输入顺序加载为跳过记录。"""
        records = [
            self._skip("mod.A.test_one", "corpus_unavailable"),
            self._skip("mod.B.test_two", "local_corpus_empty"),
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "expected_skips.json"
            path.write_text(
                json.dumps(
                    {
                        "skips": [
                            {"id": record.test_id, "reason": record.reason}
                            for record in records
                        ]
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(tuple(records), test_gate.load_manifest(path))

    def test_load_manifest_missing_or_corrupt(self) -> None:
        """清单缺失、非 JSON 与非 UTF-8 均返回稳定清单错误。"""
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing.json"
            with self.assertRaises(test_gate.ManifestError) as context:
                test_gate.load_manifest(missing)
            self.assertIn("not found", str(context.exception))
            corrupt = Path(directory) / "corrupt.json"
            corrupt.write_text("{not json", encoding="utf-8")
            with self.assertRaises(test_gate.ManifestError) as context:
                test_gate.load_manifest(corrupt)
            self.assertIn("not valid JSON", str(context.exception))
            binary = Path(directory) / "binary.json"
            binary.write_bytes(b"\xff\xfe")
            with self.assertRaises(test_gate.ManifestError) as context:
                test_gate.load_manifest(binary)
            self.assertIn("not valid UTF-8", str(context.exception))

    def test_load_manifest_rejects_bad_structure(self) -> None:
        """清单根结构、条目字段与取值不合规时全部拒绝。"""
        cases = [
            ("root_list", []),
            ("extra_root_key", {"skips": [], "note": "synthetic"}),
            ("missing_skips", {}),
            ("skips_not_list", {"skips": {}}),
            (
                "entry_extra_key",
                {
                    "skips": [
                        {
                            "id": "mod.A.test_one",
                            "reason": "corpus_unavailable",
                            "path": "data/example",
                        }
                    ]
                },
            ),
            ("entry_missing_reason", {"skips": [{"id": "mod.A.test_one"}]}),
            ("empty_id", {"skips": [{"id": " ", "reason": "corpus_unavailable"}]}),
            ("non_string_reason", {"skips": [{"id": "mod.A.test_one", "reason": 1}]}),
        ]
        for label, payload in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "expected_skips.json"
                path.write_text(json.dumps(payload), encoding="utf-8")
                with self.assertRaises(test_gate.ManifestError):
                    test_gate.load_manifest(path)

    def test_repository_manifest_is_loadable(self) -> None:
        """仓库提交的 skip 清单可由纯离线加载器读取且无重复项。"""
        repo_root = Path(test_gate.__file__).resolve().parents[1]
        records = test_gate.load_manifest(
            repo_root / "tests" / "testdata" / "expected_skips.json"
        )
        self.assertTrue(records)
        for record in records:
            self.assertTrue(record.test_id)
            self.assertTrue(record.reason)


if __name__ == "__main__":
    unittest.main()
