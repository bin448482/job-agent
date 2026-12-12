"""清理业务库中不再被读取或写入的冗余表、列与依赖视图。

默认只读预演；``--apply`` 会先把整库备份到 ``data/acceptance``，再删除
冗余对象并按 ``database/schema.sql`` 重建视图。只处理白名单内的对象，
不触碰业务仍在使用的主键、身份、消息和决定列。
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Any, Iterable

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from database.models import now_local
from database.queries import SCHEMA_PATH, open_db, transaction


REDUNDANT_TABLES: tuple[str, ...] = ("trace_records", "page_snapshots")

REDUNDANT_COLUMNS: dict[str, tuple[str, ...]] = {
    "hr_conversations": (
        "last_intent", "last_inbound_text", "last_outgoing_text", "last_outgoing_at",
        "pending_outgoing_text", "pending_outgoing_at", "last_read_at",
    ),
    "hr_messages": ("message_index",),
    "operation_records": ("worker_id",),
}

_DEPENDENT_VIEWS = ("vw_pending_conversations", "vw_operation_summary")


def _existing_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    """返回表当前列名；表不存在时返回空集合。"""

    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    if exists is None:
        return set()
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def plan(conn: sqlite3.Connection) -> dict[str, Any]:
    """列出仍存在的冗余对象与可回收行数，不写库。"""

    tables = {}
    for table in REDUNDANT_TABLES:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
        if row is not None:
            tables[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    columns = {
        f"{table}.{column}": True
        for table, names in REDUNDANT_COLUMNS.items()
        for column in names
        if column in _existing_columns(conn, table)
    }
    return {"tables": tables, "columns": columns}


def apply(conn: sqlite3.Connection, *, vacuum: bool = False) -> dict[str, Any]:
    """删除冗余视图、列和表，并按 schema.sql 重建视图。"""

    removed = {"tables": [], "columns": [], "views": 0}
    conn.execute("BEGIN")
    with transaction(conn):
        for view in _DEPENDENT_VIEWS:
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'view' AND name = ?", (view,)
            ).fetchone() is None:
                continue
            conn.execute("DROP VIEW " + view)
            removed["views"] += 1
        for table, names in REDUNDANT_COLUMNS.items():
            existing = _existing_columns(conn, table)
            for column in names:
                if column not in existing:
                    continue
                conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
                removed["columns"].append(f"{table}.{column}")
        for table in REDUNDANT_TABLES:
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
            ).fetchone() is None:
                continue
            conn.execute(f"DROP TABLE {table}")
            removed["tables"].append(table)
        # 逐条执行 schema，保留视图重建与删除操作的同一事务。
        statement = ""
        for line in SCHEMA_PATH.read_text(encoding="utf-8").splitlines(keepends=True):
            statement += line
            if sqlite3.complete_statement(statement):
                if statement.strip():
                    conn.execute(statement)
                statement = ""
        if statement.strip():
            raise ValueError("incomplete_schema_statement")
    if vacuum:
        conn.execute("VACUUM")
    return removed


def _default_db_path() -> Path:
    """读取 .env 的 DB_PATH；失败时回退到本地默认路径。"""

    try:
        from config import load_settings

        return Path(load_settings().db_path)
    except Exception:  # noqa: BLE001 - 仅用于 CLI 默认值
        return Path("data/job_agent.sqlite3")


def _backup(path: Path) -> Path:
    """写入前备份整库，返回备份路径。"""

    stamp = now_local().strftime("%Y%m%d-%H%M%S")
    target = path.parent / "acceptance" / f"backup-schema-{stamp}.sqlite3"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, target)
    return target


def run(path: Path, *, apply_changes: bool, vacuum: bool) -> dict[str, Any]:
    """执行预演或正式清理，返回脱敏摘要。"""

    if not path.exists():
        return {"status": "missing", "db": path.name}
    conn = open_db(path, initialize=False, create=False)
    try:
        result: dict[str, Any] = {
            "status": "dry_run",
            "pending": plan(conn),
        }
        if not apply_changes:
            return result
        backup = _backup(path)
        result["removed"] = apply(conn, vacuum=vacuum)
        result["status"] = "applied"
        result["backup"] = (
            str(backup.relative_to(REPO_ROOT))
            if backup.is_relative_to(REPO_ROOT)
            else backup.name
        )
        return result
    finally:
        conn.close()


def main(argv: Iterable[str] | None = None) -> int:
    """解析参数并输出单行 JSON；写入失败返回非零。"""

    parser = argparse.ArgumentParser(description="清理业务库冗余表与列（默认只读预演）")
    parser.add_argument("--db", default=str(_default_db_path()), help="业务库路径")
    parser.add_argument("--apply", action="store_true", help="真正删除；删除前自动备份")
    parser.add_argument("--vacuum", action="store_true", help="删除后执行 VACUUM 收缩文件")
    args = parser.parse_args(argv)
    try:
        result = run(Path(args.db), apply_changes=bool(args.apply), vacuum=bool(args.vacuum))
    except Exception as error:  # noqa: BLE001 - CLI 只输出稳定原因
        print(json.dumps({"status": "failed", "reason": type(error).__name__}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
