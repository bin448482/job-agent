"""初始化 job-agent 数据库 Schema。

使用方式：
    python scripts/init_database.py --db data/job_agent.sqlite3

创建完成后可用脚本 peek_schema.py 查看表结构。
"""
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from config import ConfigError, load_settings
from database.queries import SCHEMA_PATH
from workflows.records import RecordError, require_hr_capture_schema


def validate_schema(db_path: Path) -> bool:
    """只读核对业务库是否包含共享 schema 的表、列、显式索引和视图。"""
    catalog = "SELECT type, name, tbl_name FROM sqlite_master WHERE name NOT GLOB 'sqlite_*'"
    columns = "SELECT name, type, pk FROM pragma_table_info(?)"
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(":memory:")) as expected, closing(sqlite3.connect(uri, uri=True)) as actual:
        expected.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        required = set(expected.execute(catalog))
        if not required.issubset(actual.execute(catalog)):
            return False
        try:
            require_hr_capture_schema(actual)
        except RecordError:
            return False
        return all(
            set(expected.execute(columns, (name,))).issubset(actual.execute(columns, (name,)))
            for kind, name, _ in required if kind == "table"
        )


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
