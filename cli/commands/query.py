"""数据查询命令：查询职位、会话等数据。"""

import argparse
import json
import sys
from typing import Any

try:
    from database import open_db, list_jobs
except ImportError:
    # 如果 database 模块不可用，使用本地占位符
    open_db = None
    list_jobs = None


def _format_table(rows: list[dict[str, Any]], max_width: int = 100) -> str:
    """简化的表格格式输出。"""
    if not rows:
        return "No results."

    # 获取所有列
    columns = list(rows[0].keys())

    # 计算列宽
    col_widths = {col: len(col) for col in columns}
    for row in rows:
        for col in columns:
            value = str(row.get(col, ""))
            col_widths[col] = min(max(col_widths[col], len(value)), max_width)

    # 构建表头
    header = " | ".join(f"{col:{col_widths[col]}}" for col in columns)
    separator = "-+-".join("-" * col_widths[col] for col in columns)

    lines = [header, separator]

    # 添加行
    for row in rows:
        line = " | ".join(
            str(row.get(col, ""))[:col_widths[col]].ljust(col_widths[col])
            for col in columns
        )
        lines.append(line)

    return "\n".join(lines)


def query_command(args: argparse.Namespace) -> int:
    """执行数据查询命令。

    支持的子命令：
      - jobs [--pending] [--limit N] [--platform PLATFORM]
    """
    if open_db is None or list_jobs is None:
        print("Error: database module not available", file=sys.stderr)
        return 1

    subcommand = getattr(args, "subcommand", "jobs")
    output_format = getattr(args, "format", "text")
    db_path = getattr(args, "db", ":memory:")

    try:
        conn = open_db(db_path, initialize=False, create=False)
        conn.execute("PRAGMA query_only = ON")
    except Exception:
        print("Error opening database", file=sys.stderr)
        return 1

    try:
        if subcommand == "jobs":
            limit = getattr(args, "limit", 10)
            platform = getattr(args, "platform", None)

            filters = {}
            if platform:
                filters["platform"] = platform

            try:
                rows = list_jobs(conn, filters=filters, limit=limit)
            except Exception:
                print("Error querying database", file=sys.stderr)
                return 1

            if output_format == "json":
                print(json.dumps(rows, indent=2, ensure_ascii=False, default=str))
            else:
                print(_format_table(rows))

            return 0

        else:
            print(f"Unknown query subcommand: {subcommand}", file=sys.stderr)
            return 1

    finally:
        conn.close()
