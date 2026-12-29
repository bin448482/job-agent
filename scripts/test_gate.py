"""发现并运行根 unittest 测试集，核对跳过用例是否与固定清单一致。"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import unittest
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Iterable, Sequence


REPO_ROOT = Path(__file__).resolve().parents[1]
TESTS_ROOT = REPO_ROOT / "tests"
DEFAULT_MANIFEST = "tests/testdata/expected_skips.json"


class ManifestError(ValueError):
    """表示 skip 清单缺失、JSON 无效、结构不合规或包含重复 id。"""


@dataclass(frozen=True)
class SkippedTest:
    """记录一个跳过用例的稳定测试 id 与固定原因。"""

    test_id: str
    reason: str


@dataclass(frozen=True)
class SkipReasonMismatch:
    """记录同一测试 id 的清单原因与实际跳过原因不一致。"""

    test_id: str
    expected_reason: str
    actual_reason: str


@dataclass(frozen=True)
class SkipComparison:
    """保存实际跳过集合与清单的差异和门禁结论。"""

    unregistered: tuple[SkippedTest, ...]
    reason_mismatches: tuple[SkipReasonMismatch, ...]
    missing: tuple[SkippedTest, ...]
    duplicate_actual: tuple[str, ...]
    strict: bool

    @property
    def ok(self) -> bool:
        """判断本次跳过集合是否满足 strict 或非 strict 门禁规则。"""
        if self.unregistered or self.reason_mismatches or self.duplicate_actual:
            return False
        if self.strict and self.missing:
            return False
        return True


@dataclass(frozen=True)
class TestTiming:
    """记录单个测试的完整 id、所属完整模块路径、方法耗时与子测试调用次数。"""

    test_id: str
    module: str
    duration_ns: int
    subtests: int


@dataclass(frozen=True)
class ModuleTiming:
    """记录按完整模块路径聚合的耗时、测试数与子测试调用次数。"""

    module: str
    duration_ns: int
    tests: int
    subtests: int


def canonical_module_path(module: str) -> str:
    """把相对 tests 根加载的模块名统一为 tests.<module> 完整路径。"""
    if module == "tests" or module.startswith("tests."):
        return module
    return f"tests.{module}"


def aggregate_module_timings(
    timings: Iterable[TestTiming],
) -> tuple[ModuleTiming, ...]:
    """按完整模块路径聚合计时，按耗时降序并以模块路径稳定打破并列。"""
    totals: dict[str, list[int]] = {}
    for timing in timings:
        aggregate = totals.setdefault(timing.module, [0, 0, 0])
        aggregate[0] += timing.duration_ns
        aggregate[1] += 1
        aggregate[2] += timing.subtests
    ranked = [
        ModuleTiming(
            module=module,
            duration_ns=values[0],
            tests=values[1],
            subtests=values[2],
        )
        for module, values in totals.items()
    ]
    ranked.sort(key=lambda item: (-item.duration_ns, item.module))
    return tuple(ranked)


class SkipTrackingTestResult(unittest.TextTestResult):
    """收集执行、失败、错误、跳过计数以及可选的逐测试计时统计。"""

    def __init__(
        self,
        stream: object,
        descriptions: bool,
        verbosity: int,
        *,
        timing: bool = False,
        durations: object | None = None,
    ) -> None:
        """初始化记录器并保存跳过明细列表与可选计时状态。"""
        super().__init__(stream, descriptions, verbosity, durations=durations)
        self.executed = 0
        self.skip_records: list[SkippedTest] = []
        self.timing_enabled = timing
        self.timings: list[TestTiming] = []
        self._timing_test_id: str | None = None
        self._timing_module: str | None = None
        self._timing_start_ns: int | None = None
        self._timing_subtests = 0

    def startTest(self, test: unittest.TestCase) -> None:
        """在父类计数之外显式记录已执行测试数量并按需开始计时。"""
        super().startTest(test)
        self.executed += 1
        if self.timing_enabled:
            self._timing_test_id = test.id()
            self._timing_module = canonical_module_path(type(test).__module__)
            self._timing_start_ns = time.perf_counter_ns()
            self._timing_subtests = 0

    def stopTest(self, test: unittest.TestCase) -> None:
        """按需结束当前测试计时并写入逐测试记录。"""
        if self.timing_enabled:
            if self._timing_start_ns is not None:
                self.timings.append(
                    TestTiming(
                        test_id=self._timing_test_id or test.id(),
                        module=self._timing_module
                        or canonical_module_path(type(test).__module__),
                        duration_ns=time.perf_counter_ns() - self._timing_start_ns,
                        subtests=self._timing_subtests,
                    )
                )
            self._timing_test_id = None
            self._timing_module = None
            self._timing_start_ns = None
            self._timing_subtests = 0
        super().stopTest(test)

    def addSubTest(
        self,
        test: unittest.TestCase,
        subtest: unittest.TestCase,
        err: object | None,
    ) -> None:
        """保留父类子测试处理并按需累计子测试调用次数。"""
        super().addSubTest(test, subtest, err)
        if self.timing_enabled:
            self._timing_subtests += 1

    @property
    def module_timings(self) -> tuple[ModuleTiming, ...]:
        """返回按完整模块路径聚合的耗时排名；未开启计时时为空。"""
        return aggregate_module_timings(self.timings)

    def addSkip(self, test: unittest.TestCase, reason: str) -> None:
        """保留父类输出并把测试 id 与跳过原因收集为稳定记录。"""
        super().addSkip(test, reason)
        self.skip_records.append(SkippedTest(test.id(), str(reason)))

    @property
    def skipped_count(self) -> int:
        """返回记录到的跳过测试数量。"""
        return len(self.skip_records)

    @property
    def failed_count(self) -> int:
        """返回失败与意外成功总数，保持一致的门禁失败判定。"""
        return len(self.failures) + len(self.unexpectedSuccesses)

    @property
    def error_count(self) -> int:
        """返回错误测试数量。"""
        return len(self.errors)


def validate_manifest_records(records: Sequence[SkippedTest]) -> None:
    """拒绝清单中的重复测试 id，避免一个 id 对应多个原因或掩盖差异。"""
    seen: set[str] = set()
    for record in records:
        if record.test_id in seen:
            raise ManifestError(f"duplicate test id in manifest: {record.test_id}")
        seen.add(record.test_id)


def load_manifest(path: Path) -> tuple[SkippedTest, ...]:
    """读取并校验只含测试 id 与固定原因的纯合成 skip 清单。"""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ManifestError("manifest not found") from exc
    except UnicodeDecodeError as exc:
        raise ManifestError("manifest is not valid UTF-8") from exc
    except OSError as exc:
        raise ManifestError("manifest unreadable") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ManifestError("manifest is not valid JSON") from exc
    if not isinstance(data, dict) or set(data) != {"skips"}:
        raise ManifestError("manifest must be an object with only a 'skips' list")
    entries = data["skips"]
    if not isinstance(entries, list):
        raise ManifestError("manifest 'skips' must be a list")
    records: list[SkippedTest] = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict) or set(entry) != {"id", "reason"}:
            raise ManifestError(
                f"manifest entry {index} must contain only 'id' and 'reason'"
            )
        test_id = entry["id"]
        reason = entry["reason"]
        if not isinstance(test_id, str) or not test_id.strip():
            raise ManifestError(f"manifest entry {index} has invalid test id")
        if not isinstance(reason, str) or not reason.strip():
            raise ManifestError(f"manifest entry {index} has invalid reason")
        records.append(SkippedTest(test_id=test_id, reason=reason))
    validate_manifest_records(records)
    return tuple(records)


def compare_skips(
    actual: Iterable[SkippedTest],
    manifest: Iterable[SkippedTest],
    *,
    strict: bool,
) -> SkipComparison:
    """比较实际跳过记录与清单，返回未登记、原因变化、缺失与重复项。"""
    manifest_records = tuple(manifest)
    validate_manifest_records(manifest_records)
    manifest_by_id = {record.test_id: record for record in manifest_records}
    actual_records = tuple(actual)
    counts: dict[str, int] = {}
    for record in actual_records:
        counts[record.test_id] = counts.get(record.test_id, 0) + 1
    duplicate_actual = tuple(
        sorted(test_id for test_id, count in counts.items() if count > 1)
    )
    unregistered: list[SkippedTest] = []
    seen_unregistered: set[str] = set()
    mismatches: list[SkipReasonMismatch] = []
    for record in actual_records:
        expected = manifest_by_id.get(record.test_id)
        if expected is None:
            if record.test_id not in seen_unregistered:
                unregistered.append(record)
                seen_unregistered.add(record.test_id)
        elif expected.reason != record.reason:
            mismatches.append(
                SkipReasonMismatch(
                    test_id=record.test_id,
                    expected_reason=expected.reason,
                    actual_reason=record.reason,
                )
            )
    actual_ids = set(counts)
    missing = [
        record for record in manifest_records if record.test_id not in actual_ids
    ]
    return SkipComparison(
        unregistered=tuple(sorted(unregistered, key=lambda record: record.test_id)),
        reason_mismatches=tuple(
            sorted(mismatches, key=lambda mismatch: mismatch.test_id)
        ),
        missing=tuple(sorted(missing, key=lambda record: record.test_id)),
        duplicate_actual=duplicate_actual,
        strict=strict,
    )


def discover_suite(tests_root: Path) -> unittest.TestSuite:
    """按根 unittest discover 的同一入口发现 tests 目录下的全部用例。"""
    loader = unittest.TestLoader()
    return loader.discover(str(tests_root))


def run_tests(
    tests_root: Path,
    verbosity: int,
    stream: object | None = None,
    *,
    timing: bool = False,
) -> SkipTrackingTestResult:
    """只运行一次发现的测试集并返回带跳过明细与可选计时统计的自定义结果。"""
    suite = discover_suite(tests_root)
    runner = unittest.TextTestRunner(
        stream=stream,
        verbosity=verbosity,
        resultclass=partial(SkipTrackingTestResult, timing=timing),
    )
    result = runner.run(suite)
    if not isinstance(result, SkipTrackingTestResult):
        raise TypeError("unexpected unittest result type")
    return result


def format_summary(
    result: SkipTrackingTestResult,
    comparison: SkipComparison | None,
) -> list[str]:
    """生成简洁门禁汇总与只含测试 id/原因/计数的差异行。"""
    failed = result.failed_count
    errors = result.error_count
    skipped = result.skipped_count
    passed = max(0, result.executed - skipped - failed - errors)
    tests_ok = result.wasSuccessful()
    manifest_ok = comparison is None or comparison.ok
    overall = "passed" if tests_ok and manifest_ok else "failed"
    if comparison is None:
        return [
            f"test gate: executed={result.executed} passed={passed} "
            f"skipped={skipped} failed={failed} errors={errors} result={overall}"
        ]
    mode = "strict" if comparison.strict else "subset"
    lines = [
        f"test gate: executed={result.executed} passed={passed} "
        f"skipped={skipped} failed={failed} errors={errors} result={overall} "
        f"manifest_mode={mode} "
        f"manifest_result={'passed' if comparison.ok else 'failed'} "
        f"unregistered={len(comparison.unregistered)} "
        f"reason_mismatch={len(comparison.reason_mismatches)} "
        f"missing={len(comparison.missing)} "
        f"duplicate_actual={len(comparison.duplicate_actual)}"
    ]
    for record in comparison.unregistered:
        lines.append(f"unregistered skip: {record.test_id} reason={record.reason}")
    for mismatch in comparison.reason_mismatches:
        lines.append(
            f"skip reason mismatch: {mismatch.test_id} "
            f"expected={mismatch.expected_reason} actual={mismatch.actual_reason}"
        )
    if comparison.strict:
        for record in comparison.missing:
            lines.append(f"missing expected skip: {record.test_id} reason={record.reason}")
    for test_id in comparison.duplicate_actual:
        lines.append(f"duplicate actual skip: {test_id}")
    return lines


def format_timing(result: SkipTrackingTestResult) -> list[str]:
    """把可选计时统计格式化为单行确定性 JSON；未开启计时时返回空列表。"""
    if not result.timing_enabled:
        return []
    payload = {
        "tests": [
            {
                "id": timing.test_id,
                "module": timing.module,
                "duration_ns": timing.duration_ns,
                "subtests": timing.subtests,
            }
            for timing in result.timings
        ],
        "modules": [
            {
                "module": module_timing.module,
                "duration_ns": module_timing.duration_ns,
                "tests": module_timing.tests,
                "subtests": module_timing.subtests,
            }
            for module_timing in result.module_timings
        ],
    }
    return ["timing: " + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))]


def run_privacy_gate(
    repo_root: Path,
    *,
    preferences_file: Path | None = None,
    profile_file: Path | None = None,
) -> tuple[bool, list[str]]:
    """运行公开仓库隐私 lint，返回门禁结论与仅含路径/规则/字段的输出行。"""
    from scripts import check_public_privacy

    report = check_public_privacy.check_repository(
        repo_root,
        preferences_file=preferences_file,
        profile_file=profile_file,
    )
    status = "passed" if report.ok else "failed"
    lines = [
        f"privacy lint: result={status} violations={len(report.violations)}"
    ]
    for violation in report.violations:
        detail = f"privacy violation: path={violation.path} rule={violation.rule}"
        if violation.field:
            detail += f" field={violation.field}"
        lines.append(detail)
    return report.ok, lines


def main(argv: Sequence[str] | None = None) -> int:
    """解析命令行参数，校验清单与隐私后运行一次根测试集并返回门禁退出码。"""
    parser = argparse.ArgumentParser(
        description="Run root unittest suite with a skip manifest guard."
    )
    parser.add_argument(
        "--manifest",
        default=DEFAULT_MANIFEST,
        help="path to the expected skip manifest JSON",
    )
    parser.add_argument(
        "--strict-manifest",
        action="store_true",
        help="require actual skipped tests to exactly equal the manifest",
    )
    parser.add_argument(
        "--timing",
        action="store_true",
        help="collect per-test timing, subtest counts, and module ranking as JSON",
    )
    verbosity_group = parser.add_mutually_exclusive_group()
    verbosity_group.add_argument(
        "-v",
        "--verbose",
        dest="verbosity",
        action="store_const",
        const=2,
        help="print each test as it runs",
    )
    verbosity_group.add_argument(
        "-q",
        "--quiet",
        dest="verbosity",
        action="store_const",
        const=0,
        help="suppress per-test progress output",
    )
    parser.set_defaults(verbosity=1)
    args = parser.parse_args(argv)

    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    os.chdir(REPO_ROOT)
    manifest_path = Path(args.manifest)
    if not manifest_path.is_absolute():
        manifest_path = REPO_ROOT / manifest_path
    try:
        manifest = load_manifest(manifest_path)
    except ManifestError as exc:
        print(f"test gate: result=failed manifest_error={exc}")
        return 1
    privacy_ok, privacy_lines = run_privacy_gate(REPO_ROOT)
    for line in privacy_lines:
        print(line)
    if not privacy_ok:
        return 1

    result = run_tests(TESTS_ROOT, verbosity=args.verbosity, timing=args.timing)
    comparison = compare_skips(
        result.skip_records,
        manifest,
        strict=args.strict_manifest,
    )
    lines = format_summary(result, comparison)
    lines.extend(format_timing(result))
    for line in lines:
        print(line)
    return 0 if result.wasSuccessful() and comparison.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
