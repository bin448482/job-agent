"""命令行接口主入口：路由和参数解析。"""

import argparse
import sys

from config import ConfigError, Settings, load_settings

from .commands import doctor_command, query_command, workflow_command


def _make_parser(settings: Settings | None = None) -> argparse.ArgumentParser:
    """构建参数解析器；帮助和语法检查不读取本机配置文件。"""

    settings = settings or Settings()
    parser = argparse.ArgumentParser(
        prog="python -m cli",
        description="job-agent 命令行工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    subparsers = parser.add_subparsers(dest="command", help="子命令")

    # doctor 命令
    doctor_parser = subparsers.add_parser("doctor", help="诊断工具（ADB、数据库、工作流）")
    doctor_parser.add_argument(
        "subcommand",
        nargs="?",
        default="status",
        choices=["status", "adb", "database", "workflow"],
        help="诊断类型（默认：status）",
    )
    doctor_parser.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="输出格式（默认：text）",
    )
    doctor_parser.set_defaults(handler=doctor_command)

    # query 命令
    query_parser = subparsers.add_parser("query", help="数据查询工具")
    query_subparsers = query_parser.add_subparsers(dest="subcommand", help="查询类型")

    # query jobs 子命令
    jobs_parser = query_subparsers.add_parser("jobs", help="查询职位")
    jobs_parser.add_argument("--pending", action="store_true", help="仅显示待处理职位")
    jobs_parser.add_argument("--limit", type=int, default=10, help="结果数限制（默认：10）")
    jobs_parser.add_argument("--platform", help="按平台过滤")
    jobs_parser.add_argument("--format", choices=["text", "json"], default="text", help="输出格式")
    jobs_parser.add_argument("--db", default=settings.db_path, help="数据库路径（默认读取 .env 的 DB_PATH）")
    jobs_parser.set_defaults(subcommand="jobs", handler=query_command)

    # query conversations 子命令
    conv_parser = query_subparsers.add_parser("conversations", help="查询会话")
    conv_parser.add_argument("--platform", help="按平台过滤")
    conv_parser.add_argument("--format", choices=["text", "json"], default="text", help="输出格式")
    conv_parser.add_argument("--db", default=settings.db_path, help="数据库路径（默认读取 .env 的 DB_PATH）")
    conv_parser.set_defaults(subcommand="conversations", handler=query_command)

    query_parser.set_defaults(handler=query_command)

    # workflow 命令
    workflow_parser = subparsers.add_parser("workflow", help="工作流执行工具")
    workflow_parser.add_argument("workflow_id", nargs="?", help="工作流 ID；使用 new-jobs 执行 BOSS 新职位批次")
    workflow_parser.add_argument("--serial", help="绑定的 Android 设备 serial（new-jobs 必填）")
    workflow_parser.add_argument("--manual", action="store_true", help="人工已确认本次新职位批次，跳过冷却（日限仍生效）")
    workflow_parser.add_argument(
        "--max-seconds", type=int, default=600,
        help="本次工作流的总时间预算秒数（默认：600）",
    )
    workflow_parser.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="输出格式（默认：text）",
    )
    workflow_parser.set_defaults(handler=workflow_command)

    return parser


def main(argv: list[str] | None = None) -> int:
    """主函数：加载 .env 配置、解析参数并执行对应命令。"""

    try:
        arguments = list(sys.argv[1:] if argv is None else argv)
        parser = _make_parser()
        if not arguments:
            parser.print_help()
            return 0
        if any(argument in {"-h", "--help"} for argument in arguments):
            parser.parse_args(arguments)
        settings = load_settings()
        parser = _make_parser(settings)
        args = parser.parse_args(arguments)
        args.settings = settings

        # 如果没有指定命令，显示帮助信息
        if not hasattr(args, "handler"):
            parser.print_help()
            return 0

        # 执行对应的命令处理函数
        return args.handler(args)
    except KeyboardInterrupt:
        print("\nInterrupted by user", file=sys.stderr)
        return 130
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 2
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
