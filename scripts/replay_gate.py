"""运行回放测试子集并将结果归约为简洁门禁摘要。"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence


REPLAY_MODULES = (
    "tests.replay.test_catalog",
    "tests.replay.test_page_replay",
    "tests.replay.test_jobs_replay",
    "tests.replay.test_conversations_replay",
    "tests.replay.test_candidates_replay",
    "tests.replay.test_device_replay",
    "tests.replay.test_prescreen",
    "tests.replay.test_unread_graph_replay",
)


@dataclass(frozen=True)
class TestSummary:
    """保存 unittest 的执行、跳过和失败计数。"""

    executed: int
    skipped: int
    failed: int


def is_replay_related_path(path: str) -> bool:
    """判断暂存路径是否触及回放门禁覆盖范围。"""
    normalized = path.replace("\\", "/").lstrip("./")
    return normalized.startswith(("actions/boss/", "tests/replay/"))


def parse_unittest_summary(output: str) -> TestSummary:
    """从 unittest 汇总文本读取计数，不保留用例输出。"""
    ran = re.search(r"Ran\s+(\d+)\s+tests?", output)
    executed = int(ran.group(1)) if ran else 0
    skipped_match = re.search(r"skipped=(\d+)", output)
    skipped = int(skipped_match.group(1)) if skipped_match else 0
    failure_match = re.search(r"failures=(\d+)", output)
    error_match = re.search(r"errors=(\d+)", output)
    failed = (int(failure_match.group(1)) if failure_match else 0) + (
        int(error_match.group(1)) if error_match else 0
    )
    if "FAILED" in output and failed == 0:
        failed = 1
    return TestSummary(executed=executed, skipped=skipped, failed=failed)


def build_unittest_command(full: bool) -> list[str]:
    """构造指定回放子集或全量测试的 unittest 命令。"""
    command = [sys.executable, "-m", "unittest"]
    if full:
        return [*command, "discover", "-s", "tests"]
    return [*command, *REPLAY_MODULES]


def staged_paths(repo_root: Path) -> list[str]:
    """返回 Git 暂存区中的相对路径。"""
    result = subprocess.run(
        ["git", "diff", "--cached", "--name-only"],
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
    )
    return [line for line in result.stdout.splitlines() if line]


def run_gate(full: bool = False, repo_root: Path | None = None) -> int:
    """运行测试并输出仅包含汇总计数与结论的单行结果。"""
    root = repo_root or Path(__file__).resolve().parents[1]
    result = subprocess.run(
        build_unittest_command(full),
        cwd=root,
        capture_output=True,
        text=True,
    )
    summary = parse_unittest_summary(result.stdout + "\n" + result.stderr)
    conclusion = "passed" if result.returncode == 0 else "failed"
    coverage = ", coverage: incomplete (skipped tests)" if summary.skipped else ""
    print(
        f"replay gate: executed={summary.executed}, skipped={summary.skipped}, "
        f"failed={summary.failed}, result={conclusion}{coverage}"
    )
    return 0 if result.returncode == 0 else 1


def main(argv: Sequence[str] | None = None) -> int:
    """解析命令行选项并按暂存文件范围选择是否运行门禁。"""
    parser = argparse.ArgumentParser(description="Run the replay test gate.")
    parser.add_argument("--staged", action="store_true", help="run only for staged replay-related files")
    parser.add_argument("--full", action="store_true", help="run all tests instead of the replay subset")
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    if args.staged and not any(is_replay_related_path(path) for path in staged_paths(root)):
        print("skip: no replay-related staged files")
        return 0
    return run_gate(full=args.full, repo_root=root)


if __name__ == "__main__":
    raise SystemExit(main())
