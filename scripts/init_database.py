"""初始化 job-agent 数据库 Schema。

使用方式：
    python scripts/init_database.py --db data/job_agent.sqlite3

创建完成后可用脚本 peek_schema.py 查看表结构。
"""
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from config import ConfigError, load_settings
from database.queries import SCHEMA_PATH
from workflows.records import RecordError, require_hr_capture_schema


def validate_schema_report(db_path: Path) -> dict[str, Any]:
    """只读检查共享 schema 对象、关键索引属性和时间戳格式计数。"""
    catalog = "SELECT type, name, tbl_name FROM sqlite_master WHERE name NOT GLOB 'sqlite_*'"
    columns = "SELECT name, type, pk FROM pragma_table_info(?)"
    report: dict[str, Any] = {
        "valid": False,
        "reason_codes": [],
        "missing_objects": [],
        "timestamp_formats": {},
        "remediation": [],
    }
    try:
        uri = Path(db_path).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(":memory:")) as expected, closing(sqlite3.connect(uri, uri=True)) as actual:
            expected.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
            required = set(expected.execute(catalog))
            actual_catalog = set(actual.execute(catalog))
            missing = sorted(required - actual_catalog)
            report["missing_objects"] = [
                {"type": kind, "name": name, "table": table}
                for kind, name, table in missing
            ]
            if missing:
                report["reason_codes"].append("schema_objects_missing")

            missing_columns = False
            for kind, name, _ in required:
                if kind != "table" or (kind, name, _) not in actual_catalog:
                    continue
                if not set(expected.execute(columns, (name,))).issubset(actual.execute(columns, (name,))):
                    missing_columns = True
            if missing_columns:
                report["reason_codes"].append("schema_columns_missing")

            try:
                require_hr_capture_schema(actual)
            except RecordError:
                report["reason_codes"].append("hr_capture_schema_invalid")

            actual_objects = {(kind, name): table for kind, name, table in actual_catalog}
            identity_exists = actual_objects.get(("index", "ux_hr_conversations_identity")) == "hr_conversations"
            identity_info = next(
                (row for row in actual.execute("PRAGMA index_list('hr_conversations')") if row[1] == "ux_hr_conversations_identity"),
                None,
            )
            if not identity_exists or identity_info is None or not bool(identity_info[2]) or not bool(identity_info[4]):
                report["reason_codes"].append("identity_index_invalid")

            timestamp_columns = {
                "jobs": ("first_seen_at", "last_seen_at", "last_opened_at", "continue_clicked_at", "created_at", "updated_at"),
                "job_listing_aliases": ("created_at", "updated_at"),
                "job_discoveries": ("discovered_at", "created_at"),
                "hr_conversations": ("created_at", "updated_at"),
                "hr_messages": ("observed_at", "created_at", "updated_at"),
                "operation_records": ("started_at", "ended_at", "created_at"),
                "workflow_decisions": ("action_at", "created_at", "updated_at"),
            }
            actual_tables = {name for kind, name, _ in actual_catalog if kind == "table"}
            format_mixed = False
            for table, names in timestamp_columns.items():
                if table not in actual_tables:
                    continue
                available = {row[1] for row in actual.execute(f"PRAGMA table_info('{table}')")}
                for column in names:
                    if column not in available:
                        continue
                    # Classify only the two known persisted formats; return counts, never values.
                    counts = actual.execute(
                        f"SELECT "
                        f"SUM(CASE WHEN substr({column}, 1, 19) GLOB '????-??-?? ??:??:??' THEN 1 ELSE 0 END), "
                        f"SUM(CASE WHEN substr({column}, 11, 1) = 'T' AND substr({column}, -6) = '+08:00' THEN 1 ELSE 0 END) "
                        f"FROM {table} WHERE {column} IS NOT NULL"
                    ).fetchone()
                    legacy_count, local_count = (int(value or 0) for value in counts)
                    report["timestamp_formats"][f"{table}.{column}"] = {
                        "legacy_space_count": legacy_count,
                        "local_iso_0800_count": local_count,
                    }
                    if legacy_count and local_count:
                        format_mixed = True
            if format_mixed:
                report["reason_codes"].append("timestamp_format_mixed")
                report["remediation"].append("Run scripts/migrate_database.py to normalize legacy timestamps before retrying.")

            report["valid"] = not report["reason_codes"]
    except (OSError, sqlite3.Error, ValueError):
        report["reason_codes"].append("database_unreadable")
    return report


def validate_schema(db_path: Path) -> bool:
    """保持原有布尔接口，返回共享 schema 与时间格式是否均有效。"""
    return bool(validate_schema_report(db_path)["valid"])


def init_database(db_path: str) -> None:
    """创建数据库并执行 schema.sql。"""
    db_file = Path(db_path)
    db_file.parent.mkdir(parents=True, exist_ok=True)

    # 若数据库已存在，建议用户备份
    if db_file.exists():
        print(f"⚠️  数据库文件已存在: {db_file}")
        response = input("是否覆盖？(y/N): ").strip().lower()
        if response != 'y':
            print("取消初始化。")
            sys.exit(0)

    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()

    # 读取 schema.sql
    schema_path = SCHEMA_PATH
    if not schema_path.exists():
        print(f"❌ 找不到 schema 文件: {schema_path}")
        sys.exit(1)

    with open(schema_path, 'r', encoding='utf-8') as f:
        schema_sql = f.read()

    # 执行 schema
    try:
        cursor.executescript(schema_sql)
        conn.commit()
        print(f"✅ 数据库初始化成功: {db_file}")

        # 显示表列表
        tables = cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
        print(f"📋 创建了 {len(tables)} 张表:")
        for (name,) in tables:
            count = cursor.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
            print(f"   - {name:40} (行数: {count})")

    except sqlite3.Error as e:
        print(f"❌ 初始化失败: {e}")
        sys.exit(1)
    finally:
        conn.close()


if __name__ == '__main__':
    import argparse

    parser = argparse.ArgumentParser(description='初始化 job-agent 数据库')
    try:
        default_db = load_settings().db_path
    except ConfigError as error:
        parser.error(f'配置错误: {error}')
    parser.add_argument(
        '--db',
        default=default_db,
        help='数据库文件路径（默认读取 .env 的 DB_PATH）'
    )
    args = parser.parse_args()

    init_database(args.db)
