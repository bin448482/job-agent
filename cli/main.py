"""解析项目 CLI 参数并分派 doctor 子命令。"""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from .commands.doctor import run_doctor


def build_parser() -> argparse.ArgumentParser:
    """构建项目 CLI 参数解析器并注册 doctor check/fix。"""
    parser = argparse.ArgumentParser(prog="python -m cli")
    commands = parser.add_subparsers(dest="command", required=True)
    doctor = commands.add_parser("doctor", help="检查或修复本地运行环境")
    doctor_commands = doctor.add_subparsers(dest="doctor_command", required=True)
    for name in ("check", "fix"):
        command = doctor_commands.add_parser(name, help=f"运行 doctor {name}")
        command.add_argument("--json", action="store_true", dest="json_output", help="输出稳定 JSON 契约")
        command.set_defaults(_doctor_command=name)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """解析命令行参数，执行选定命令并返回其退出码。"""
    args = build_parser().parse_args(argv)
    if args.command == "doctor":
        return run_doctor(args._doctor_command, json_output=args.json_output)
    raise AssertionError(f"unhandled command: {args.command}")

\n