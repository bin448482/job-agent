"""验证 scripts/test_gate.py 的 skip 清单比较与可选计时统计逻辑，不运行全量套件。"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import textwrap
import unittest
import uuid
from pathlib import Path
from typing import Iterator

from scripts import test_gate


_BASIC_TEST_SOURCE = textwrap.dedent(
    """\
    import unittest


    class SampleTests(unittest.TestCase):
        def test_plain(self):
            self.assertTrue(True)

        def test_subtests(self):
            for index in range(2):
                with self.subTest(index=index):
                    self.assertTrue(True)
    """
)

_SUBTEST_TEST_SOURCE = textwrap.dedent(
    """\
    import unittest


    class SubtestTests(unittest.TestCase):
        def test_alpha_subtests(self):
            for index in range(3):
                with self.subTest(index=index):
                    self.assertTrue(True)

        def test_beta_plain(self):
            self.assertTrue(True)
    """
)

_OUTCOME_TEST_SOURCE = textwrap.dedent(
    """\
    import unittest


    class GateTests(unittest.TestCase):
        def test_error(self):
            raise RuntimeError("synthetic error")

        def test_fail(self):
            self.fail("synthetic failure")

        def test_failing_subtests(self):
            for index in range(2):
                with self.subTest(index=index):
                    self.assertEqual(index, 0)

        def test_pass(self):
            self.assertTrue(True)

        @unittest.skip("synthetic_decorator_skip")
        def test_skip_decorator(self):
            self.assertTrue(True)

        def test_skip_explicit(self):
            self.skipTest("synthetic_skip_reason")
    """
)

_DUPLICATE_NAME_SOURCE = textwrap.dedent(
    """\
    import unittest


    class SameNameTests(unittest.TestCase):
        def test_same_name(self):
            self.assertTrue(True)
    """
)


@contextlib.contextmanager
def synthetic_test_root(files: dict[str, str], prefix: str) -> Iterator[Path]:
    """写入临时合成测试包并在退出时恢复 sys.path 与新增的 sys.modules。"""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for relative, content in files.items():
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        original_path = list(sys.path)
        original_modules = set(sys.modules)
        try:
            yield root
        finally:
            sys.path[:] = original_path
            for module_name in list(sys.modules):
                if (
                    module_name not in original_modules
                    and module_name.startswith(prefix)
                ):
                    del sys.modules[module_name]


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


class TimingStatisticsTests(unittest.TestCase):
    """覆盖可选计时开关、完整 id、耗时字段、子测试次数、模块排名与默认兼容。"""

    @staticmethod
    def _package_files(package: str, module: str, source: str) -> dict[str, str]:
        """构造单个合成测试包的文件字典。"""
        return {
            f"{package}/__init__.py": '"""合成临时测试包。"""\n',
            f"{package}/{module}.py": source,
        }

    def test_timing_disabled_keeps_default_output_and_no_statistics(self) -> None:
        """关闭计时不收集统计，汇总输出与执行结果保持不变。"""
        suffix = uuid.uuid4().hex[:8]
        prefix = f"gate_timing_{suffix}_"
        package = f"{prefix}basic"
        files = self._package_files(package, "test_sample", _BASIC_TEST_SOURCE)
        expected_summary = [
            "test gate: executed=2 passed=2 skipped=0 failed=0 errors=0 result=passed"
        ]
        with synthetic_test_root(files, prefix) as root:
            for verbosity in (0, 2):
                with self.subTest(verbosity=verbosity):
                    default_result = test_gate.run_tests(root, verbosity, io.StringIO())
                    timed_result = test_gate.run_tests(
                        root,
                        verbosity=verbosity,
                        stream=io.StringIO(),
                        timing=True,
                    )
                    self.assertFalse(default_result.timing_enabled)
                    self.assertEqual([], default_result.timings)
                    self.assertEqual((), default_result.module_timings)
                    self.assertEqual([], test_gate.format_timing(default_result))
                    self.assertTrue(default_result.wasSuccessful())
                    self.assertEqual(
                        expected_summary,
                        test_gate.format_summary(default_result, None),
                    )
                    self.assertEqual(
                        expected_summary,
                        test_gate.format_summary(timed_result, None),
                    )
                    self.assertEqual(2, default_result.executed)
                    self.assertEqual(default_result.executed, timed_result.executed)
                    timed_lines = test_gate.format_timing(timed_result)
                    self.assertEqual(1, len(timed_lines))
                    self.assertTrue(timed_lines[0].startswith("timing: "))

    def test_timing_records_full_ids_durations_and_subtest_counts(self) -> None:
        """开启计时记录完整测试 id、整数耗时、子测试次数与模块聚合。"""
        suffix = uuid.uuid4().hex[:8]
        prefix = f"gate_timing_{suffix}_"
        package = f"{prefix}subtests"
        files = self._package_files(package, "test_sample", _SUBTEST_TEST_SOURCE)
        module = f"tests.{package}.test_sample"
        alpha_id = f"{package}.test_sample.SubtestTests.test_alpha_subtests"
        beta_id = f"{package}.test_sample.SubtestTests.test_beta_plain"
        with synthetic_test_root(files, prefix) as root:
            result = test_gate.run_tests(
                root, verbosity=0, stream=io.StringIO(), timing=True
            )
            self.assertTrue(result.timing_enabled)
            self.assertEqual(
                [alpha_id, beta_id],
                [item.test_id for item in result.timings],
            )
            by_id = {item.test_id: item for item in result.timings}
            for test_id in (alpha_id, beta_id):
                with self.subTest(test_id=test_id):
                    timing = by_id[test_id]
                    self.assertEqual(module, timing.module)
                    self.assertIsInstance(timing.duration_ns, int)
                    self.assertGreaterEqual(timing.duration_ns, 0)
            self.assertEqual(3, by_id[alpha_id].subtests)
            self.assertEqual(0, by_id[beta_id].subtests)
            self.assertEqual(1, len(result.module_timings))
            module_timing = result.module_timings[0]
            self.assertEqual(module, module_timing.module)
            self.assertEqual(2, module_timing.tests)
            self.assertEqual(3, module_timing.subtests)
            self.assertEqual(
                sum(item.duration_ns for item in result.timings),
                module_timing.duration_ns,
            )

    def test_module_ranking_uses_full_paths_and_stable_sort(self) -> None:
        """完整模块路径区分同名文件，并按耗时降序、模块名稳定打破并列。"""
        with self.subTest(scope="canonical_module_path"):
            self.assertEqual(
                "tests.test_workflows.test_inbox_reply_flow",
                test_gate.canonical_module_path("test_workflows.test_inbox_reply_flow"),
            )
            self.assertEqual(
                "tests.test_scripts.test_test_gate",
                test_gate.canonical_module_path("tests.test_scripts.test_test_gate"),
            )
            self.assertEqual("tests", test_gate.canonical_module_path("tests"))
        timings = [
            test_gate.TestTiming(
                test_id="tests.beta.test_dup.SameNameTests.test_same_name",
                module="tests.beta.test_dup",
                duration_ns=200,
                subtests=0,
            ),
            test_gate.TestTiming(
                test_id="tests.alpha.test_dup.SameNameTests.test_one",
                module="tests.alpha.test_dup",
                duration_ns=100,
                subtests=1,
            ),
            test_gate.TestTiming(
                test_id="tests.replay.test_candidates_replay.CandidateReplayTests.test_top",
                module="tests.replay.test_candidates_replay",
                duration_ns=500,
                subtests=2,
            ),
            test_gate.TestTiming(
                test_id="tests.alpha.test_dup.SameNameTests.test_two",
                module="tests.alpha.test_dup",
                duration_ns=100,
                subtests=0,
            ),
        ]
        self.assertEqual(
            (
                test_gate.ModuleTiming(
                    "tests.replay.test_candidates_replay", 500, 1, 2
                ),
                test_gate.ModuleTiming("tests.alpha.test_dup", 200, 2, 1),
                test_gate.ModuleTiming("tests.beta.test_dup", 200, 1, 0),
            ),
            test_gate.aggregate_module_timings(timings),
        )
        self.assertEqual((), test_gate.aggregate_module_timings([]))

        suffix = uuid.uuid4().hex[:8]
        prefix = f"gate_timing_{suffix}_"
        alpha_package = f"{prefix}alpha"
        beta_package = f"{prefix}beta"
        files = {
            f"{alpha_package}/__init__.py": '"""合成同名包。"""\n',
            f"{alpha_package}/test_dup.py": _DUPLICATE_NAME_SOURCE,
            f"{beta_package}/__init__.py": '"""合成同名包。"""\n',
            f"{beta_package}/test_dup.py": _DUPLICATE_NAME_SOURCE,
        }
        with synthetic_test_root(files, prefix) as root:
            result = test_gate.run_tests(
                root, verbosity=0, stream=io.StringIO(), timing=True
            )
            self.assertEqual(
                {
                    f"tests.{alpha_package}.test_dup",
                    f"tests.{beta_package}.test_dup",
                },
                {item.module for item in result.module_timings},
            )
            self.assertEqual(2, len(result.module_timings))
            self.assertEqual(
                list(result.module_timings),
                sorted(
                    result.module_timings,
                    key=lambda item: (-item.duration_ns, item.module),
                ),
            )
            self.assertEqual(2, sum(item.tests for item in result.module_timings))

    def test_timing_preserves_failures_skips_and_manifest_contract(self) -> None:
        """失败/错误/skip 仍被计时收集，strict/subset 判定与默认运行一致。"""
        suffix = uuid.uuid4().hex[:8]
        prefix = f"gate_timing_{suffix}_"
        package = f"{prefix}outcomes"
        files = self._package_files(package, "test_sample", _OUTCOME_TEST_SOURCE)
        module_prefix = f"{package}.test_sample.GateTests"
        skipped_ids = {
            f"{module_prefix}.test_skip_decorator": "synthetic_decorator_skip",
            f"{module_prefix}.test_skip_explicit": "synthetic_skip_reason",
        }
        with synthetic_test_root(files, prefix) as root:
            default_result = test_gate.run_tests(
                root, verbosity=0, stream=io.StringIO()
            )
            timed_result = test_gate.run_tests(
                root, verbosity=0, stream=io.StringIO(), timing=True
            )
            for result in (default_result, timed_result):
                self.assertEqual(6, result.executed)
                self.assertEqual(2, result.skipped_count)
                self.assertEqual(2, result.failed_count)
                self.assertEqual(1, result.error_count)
                self.assertFalse(result.wasSuccessful())
                self.assertEqual(
                    {
                        test_gate.SkippedTest(test_id, reason)
                        for test_id, reason in skipped_ids.items()
                    },
                    set(result.skip_records),
                )
            self.assertEqual(default_result.skip_records, timed_result.skip_records)
            timing_by_id = {item.test_id: item for item in timed_result.timings}
            self.assertEqual(6, len(timing_by_id))
            for test_id in (
                f"{module_prefix}.test_skip_explicit",
                f"{module_prefix}.test_skip_decorator",
                f"{module_prefix}.test_fail",
                f"{module_prefix}.test_error",
                f"{module_prefix}.test_pass",
            ):
                with self.subTest(test_id=test_id):
                    self.assertIn(test_id, timing_by_id)
            self.assertEqual(
                2,
                timing_by_id[f"{module_prefix}.test_failing_subtests"].subtests,
            )
            self.assertEqual(6, timed_result.module_timings[0].tests)
            self.assertEqual(2, timed_result.module_timings[0].subtests)

            exact_manifest = [
                test_gate.SkippedTest(test_id, reason)
                for test_id, reason in sorted(skipped_ids.items())
            ]
            superset_manifest = exact_manifest + [
                test_gate.SkippedTest(
                    "tests.other.test_expected", "corpus_unavailable"
                )
            ]
            for manifest, strict in (
                (exact_manifest, False),
                (exact_manifest, True),
                (superset_manifest, False),
                (superset_manifest, True),
            ):
                with self.subTest(case=(len(manifest), strict)):
                    default_comparison = test_gate.compare_skips(
                        default_result.skip_records, manifest, strict=strict
                    )
                    timed_comparison = test_gate.compare_skips(
                        timed_result.skip_records, manifest, strict=strict
                    )
                    self.assertEqual(default_comparison, timed_comparison)
                    self.assertEqual(
                        test_gate.format_summary(
                            default_result, default_comparison
                        ),
                        test_gate.format_summary(timed_result, timed_comparison),
                    )

    def test_timing_output_is_deterministic_json_without_local_paths(self) -> None:
        """计时输出为单行紧凑 JSON，字段与排序稳定且不含本机路径。"""
        suffix = uuid.uuid4().hex[:8]
        prefix = f"gate_timing_{suffix}_"
        package = f"{prefix}output"
        files = self._package_files(package, "test_sample", _SUBTEST_TEST_SOURCE)
        with synthetic_test_root(files, prefix) as root:
            result = test_gate.run_tests(
                root, verbosity=0, stream=io.StringIO(), timing=True
            )
            lines = test_gate.format_timing(result)
            self.assertEqual(lines, test_gate.format_timing(result))
            self.assertEqual(1, len(lines))
            line = lines[0]
            self.assertTrue(line.startswith("timing: "))
            self.assertNotIn(str(root), line)
            self.assertNotIn("\\", line)
            self.assertNotIn("/", line)
            payload = json.loads(line[len("timing: ") :])
            self.assertEqual(["tests", "modules"], list(payload))
            self.assertEqual(
                [
                    {
                        "id": item.test_id,
                        "module": item.module,
                        "duration_ns": item.duration_ns,
                        "subtests": item.subtests,
                    }
                    for item in result.timings
                ],
                payload["tests"],
            )
            self.assertEqual(
                [
                    {
                        "module": item.module,
                        "duration_ns": item.duration_ns,
                        "tests": item.tests,
                        "subtests": item.subtests,
                    }
                    for item in result.module_timings
                ],
                payload["modules"],
            )


if __name__ == "__main__":
    unittest.main()
