#!/usr/bin/env python3
"""从仓库根目录运行 job-agent doctor check/fix。"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


def find_repo_root(start: Path) -> Path | None:
    """向上查找同时包含 AGENTS.md 和 cli/__main__.py 的仓库根。"""

    for candidate in (start, *start.parents):
        if (candidate / "AGENTS.md").is_file() and (candidate / "cli" / "__main__.py").is_file():
            return candidate
    return None


def build_command(repo: Path, command: str, json_output: bool, extra: list[str]) -> list[str]:
    """构造 doctor 子进程命令，保持与 CLI 一致。"""

    argv = [sys.executable, "-m", "cli", "doctor", command]
    if json_output:
        argv.append("--json")
    argv.extend(extra)
    return argv


def main(argv: list[str] | None = None) -> int:
    """解析参数并在仓库根执行 doctor，返回其退出码。"""

    parser = argparse.ArgumentParser(
        description="运行 job-agent doctor check/fix",
        epilog="示例: doctor.py check --json | doctor.py fix",
    )
    parser.add_argument("command", nargs="?", choices=("check", "fix"), default="check")
    parser.add_argument("--json", action="store_true", dest="json_output", help="输出稳定 JSON")
    parser.add_argument("--repo", type=Path, help="job-agent 仓库根目录（默认自动查找）")
    args, extra = parser.parse_known_args(argv)

    script_dir = Path(__file__).resolve().parent
    repo = args.repo.resolve() if args.repo else find_repo_root(script_dir)
    if repo is None:
        print(
            "错误：未找到 job-agent 仓库根目录。请在仓库内运行，或用 --repo 指定。",
            file=sys.stderr,
        )
        return 2
    if not (repo / "cli" / "__main__.py").is_file():
        print(f"错误：{repo} 不是 job-agent 仓库根目录（缺少 cli/__main__.py）。", file=sys.stderr)
        return 2

    command = build_command(repo, args.command, args.json_output, extra)
    try:
        return subprocess.call(command, cwd=repo)
    except OSError as error:
        print(f"错误：无法启动 doctor：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
