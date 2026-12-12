"""一次性迁移 job-agent 业务库结构与数据，并提供默认只读预演。

默认只读预演；显式传入 ``--apply`` 才会写入，并在写入前把整库备份到
``data/acceptance``。脚本只处理现有七表，不新增表或列。
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from database.models import LOCAL_TZ, now_local
from database.queries import SCHEMA_PATH, boss_conversation_key, open_db, transaction


TIMESTAMP_COLUMNS: dict[str, tuple[str, ...]] = {
    "jobs": ("first_seen_at", "last_seen_at", "last_opened_at", "continue_clicked_at",
             "created_at", "updated_at"),
    "job_listing_aliases": ("created_at", "updated_at"),
    "job_discoveries": ("discovered_at", "created_at"),
    "hr_conversations": ("created_at", "updated_at"),
    "hr_messages": ("observed_at", "created_at", "updated_at"),
    "operation_records": ("started_at", "ended_at", "created_at"),
    "workflow_decisions": ("created_at", "updated_at", "action_at"),
}

LEGACY_MESSAGE_PREFIX = "boss:boss:observed:"
MESSAGE_PREFIX = "boss:observed:"
_SCHEMA_OBJECT_RE = re.compile(
    r"CREATE\s+(?:TABLE|(?:UNIQUE\s+)?INDEX|VIEW)\s+IF\s+NOT\s+EXISTS\s+([A-Za-z_][A-Za-z0-9_]*)",
    re.IGNORECASE,
)


def _normalize_text(value: Any) -> str:
    """合并空白并裁剪首尾，用于会话身份匹配。"""

    return " ".join(value.split()) if isinstance(value, str) else ""


def normalize_timestamp(value: str) -> str | None:
    """把任意受支持的旧时间格式转换为统一的 +08:00 ISO-8601。"""

    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        if " " not in text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace(" ", "T"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        # 旧 schema 的 CURRENT_TIMESTAMP 是 UTC，无时区值按 UTC 解释。
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(LOCAL_TZ).isoformat(timespec="seconds")


def _replace_strings(value: Any, old: str, new: str) -> Any:
    """递归替换 JSON 内与 old 完全相等的字符串，返回新的结构。"""

    if isinstance(value, str):
        return new if value == old else value
    if isinstance(value, list):
        return [_replace_strings(item, old, new) for item in value]
    if isinstance(value, dict):
        return {key: _replace_strings(item, old, new) for key, item in value.items()}
    return value


def _decode(value: str | None) -> Any:
    """解析 JSON；无法解析时返回 None，由调用方决定是否跳过。"""

    if not value:
        return None
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def plan_timestamps(conn: sqlite3.Connection) -> dict[str, int]:
    """统计需要规范化的时间列数量，不写库。"""

    changes: dict[str, int] = {}
    for table, columns in TIMESTAMP_COLUMNS.items():
        for column in columns:
            rows = conn.execute(
                f"SELECT rowid, {column} FROM {table} WHERE {column} IS NOT NULL"
            ).fetchall()
            changed = 0
            for _, value in rows:
                normalized = normalize_timestamp(str(value))
                if normalized is not None and normalized != value:
                    changed += 1
            if changed:
                changes[f"{table}.{column}"] = changed
    return changes


def apply_timestamps(conn: sqlite3.Connection) -> int:
    """把全部时间列写回统一的 +08:00 ISO-8601，返回修改行数。"""

    changed = 0
    for table, columns in TIMESTAMP_COLUMNS.items():
        for column in columns:
            rows = conn.execute(
                f"SELECT rowid, {column} FROM {table} WHERE {column} IS NOT NULL"
            ).fetchall()
            for rowid, value in rows:
                normalized = normalize_timestamp(str(value))
                if normalized is not None and normalized != value:
                    conn.execute(
                        f"UPDATE {table} SET {column} = ? WHERE rowid = ?",
                        (normalized, rowid),
                    )
                    changed += 1
    return changed


def plan_message_keys(conn: sqlite3.Connection) -> dict[str, int]:
    """统计需要去掉重复 ``boss:boss:`` 前缀的消息与决定。"""

    rows = conn.execute(
        "SELECT message_key FROM hr_messages WHERE message_key LIKE 'boss:boss:%'"
    ).fetchall()
    keys = [str(row[0]) for row in rows]
    replacements = {key: key.replace(LEGACY_MESSAGE_PREFIX, MESSAGE_PREFIX) for key in keys}
    existing = {
        str(row[0]) for row in conn.execute(
            "SELECT message_key FROM hr_messages WHERE message_key NOT LIKE 'boss:boss:%'"
        ).fetchall()
    }
    collisions = [key for key in replacements.values() if key in existing]
    return {
        "messages": len(keys),
        "collisions": len(collisions),
    }


def apply_message_keys(conn: sqlite3.Connection) -> int:
    """去掉旧消息键的重复前缀，并同步决定与 JSON 证据中的引用。"""

    rows = conn.execute(
        "SELECT rowid, conversation_key, message_key FROM hr_messages"
        " WHERE message_key LIKE 'boss:boss:%'"
    ).fetchall()
    changed = 0
    for rowid, conversation_key, message_key in rows:
        new_key = str(message_key).replace(LEGACY_MESSAGE_PREFIX, MESSAGE_PREFIX)
        if new_key == message_key:
            continue
        collision = conn.execute(
            "SELECT 1 FROM hr_messages WHERE message_key = ? AND rowid <> ?",
            (new_key, rowid),
        ).fetchone()
        if collision is not None:
            raise RuntimeError(f"message_key_collision:{conversation_key}")
        conn.execute(
            "UPDATE hr_messages SET message_key = ? WHERE rowid = ?", (new_key, rowid)
        )
        conn.execute(
            "UPDATE workflow_decisions SET subject_key = ?"
            " WHERE subject_type = 'message' AND subject_key = ?",
            (new_key, str(message_key)),
        )
        for decision_rowid, value in conn.execute(
            "SELECT rowid, decision_value FROM workflow_decisions"
            " WHERE decision_value LIKE ?", (f"%{message_key}%",)
        ).fetchall():
            decoded = _decode(value)
            if decoded is None:
                continue
            updated = _replace_strings(decoded, str(message_key), new_key)
            if updated != decoded:
                conn.execute(
                    "UPDATE workflow_decisions SET decision_value = ? WHERE rowid = ?",
                    (json.dumps(updated, ensure_ascii=False, separators=(",", ":")), decision_rowid),
                )
        changed += 1
    return changed


def _conversation_groups(conn: sqlite3.Connection) -> list[tuple[str, str, list[sqlite3.Row]]]:
    """按平台+公司+联系人对会话分组，只返回有公司且多于一条的组。"""

    rows = conn.execute(
        "SELECT * FROM hr_conversations WHERE platform = 'boss' ORDER BY updated_at"
    ).fetchall()
    groups: dict[tuple[str, str], list[sqlite3.Row]] = {}
    for row in rows:
        company = _normalize_text(row["company"])
        contact = _normalize_text(row["contact_name"])
        if not company or not contact:
            continue
        groups.setdefault((company, contact), []).append(row)
    return [
        (company, contact, items)
        for (company, contact), items in groups.items() if len(items) > 1
    ]


def plan_conversations(conn: sqlite3.Connection) -> dict[str, Any]:
    """只读预演重复会话合并，不返回姓名或公司明文。"""

    groups = _conversation_groups(conn)
    details = []
    for company, contact, rows in groups:
        canonical = boss_conversation_key(company, contact)
        details.append({
            "canonical": canonical,
            "sources": [str(row["conversation_key"]) for row in rows],
            "messages": sum(
                conn.execute(
                    "SELECT COUNT(*) FROM hr_messages WHERE conversation_key = ?",
                    (str(row["conversation_key"]),),
                ).fetchone()[0]
                for row in rows
            ),
        })
    return {"groups": len(groups), "details": details}


def _merged_values(target: sqlite3.Row | None, rows: list[sqlite3.Row]) -> dict[str, Any]:
    """按最新非空值合并会话字段；创建时间取最早，更新时间取最晚。"""

    ordered = sorted(rows, key=lambda row: str(row["updated_at"] or ""))

    def pick(field: str) -> Any:
        for row in reversed(ordered):
            value = row[field]
            if isinstance(value, str):
                if value.strip():
                    return value
            elif value is not None:
                return value
        return target[field] if target is not None else None

    return {
        "platform": "boss",
        "contact_name": pick("contact_name"),
        "company": pick("company"),
        "position": pick("position"),
        "recruiter_id": pick("recruiter_id"),
        "job_id": pick("job_id"),
        "created_at": min(str(row["created_at"]) for row in ordered),
        "updated_at": max(str(row["updated_at"]) for row in ordered),
    }


def apply_conversations(conn: sqlite3.Connection) -> dict[str, Any]:
    """把重复会话合并到规范键，并同步消息、决定和 JSON 引用。"""

    groups = _conversation_groups(conn)
    merged_groups = 0
    moved_messages = 0
    moved_decisions = 0
    for company, contact, rows in groups:
        canonical = boss_conversation_key(company, contact)
        by_key = {str(row["conversation_key"]): row for row in rows}
        target = by_key.get(canonical)
        sources = [row for row in rows if str(row["conversation_key"]) != canonical]
        values = _merged_values(target, rows)
        for source in sources:
            old_key = str(source["conversation_key"])
            moved_messages += conn.execute(
                "UPDATE hr_messages SET conversation_key = ? WHERE conversation_key = ?",
                (canonical, old_key),
            ).rowcount
            moved_decisions += conn.execute(
                "UPDATE workflow_decisions SET subject_key = ?"
                " WHERE subject_type = 'conversation' AND subject_key = ?",
                (canonical, old_key),
            ).rowcount
            for decision_rowid, value in conn.execute(
                "SELECT rowid, decision_value FROM workflow_decisions"
                " WHERE decision_value LIKE ?", (f"%{old_key}%",)
            ).fetchall():
                decoded = _decode(value)
                if decoded is None:
                    continue
                updated = _replace_strings(decoded, old_key, canonical)
                if updated != decoded:
                    conn.execute(
                        "UPDATE workflow_decisions SET decision_value = ? WHERE rowid = ?",
                        (json.dumps(updated, ensure_ascii=False, separators=(",", ":")), decision_rowid),
                    )
            conn.execute("DELETE FROM hr_conversations WHERE conversation_key = ?", (old_key,))
        if target is None:
            conn.execute(
                """INSERT INTO hr_conversations
                   (conversation_key, platform, contact_name, company, position, recruiter_id,
                    job_id, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    canonical, values["platform"], values["contact_name"], values["company"],
                    values["position"], values["recruiter_id"], values["job_id"],
                    values["created_at"], values["updated_at"],
                ),
            )
        else:
            conn.execute(
                """UPDATE hr_conversations SET company = ?, position = ?, recruiter_id = ?,
                   job_id = ?, created_at = ?, updated_at = ?
                   WHERE conversation_key = ?""",
                (
                    values["company"], values["position"], values["recruiter_id"], values["job_id"],
                    values["created_at"], values["updated_at"], canonical,
                ),
            )
        merged_groups += 1
    return {
        "groups": merged_groups,
        "moved_messages": moved_messages,
        "moved_decisions": moved_decisions,
    }


def plan_operation_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """统计 operation_records 计数与 workflow_decisions 实际行数不一致的数量。"""

    row = conn.execute(
        """SELECT COUNT(*) FROM operation_records o
           WHERE o.action_count <> (
                 SELECT COUNT(*) FROM workflow_decisions w
                 WHERE w.operation_id = o.operation_id AND w.action_taken = 1)
              OR o.decisions_count <> (
                 SELECT COUNT(*) FROM workflow_decisions w
                 WHERE w.operation_id = o.operation_id)"""
    ).fetchone()
    return {"mismatched": int(row[0])}


def plan_schema_structure(conn: sqlite3.Connection) -> dict[str, bool]:
    """检查待下线视图、旧运行明细列和会话表内联唯一约束。"""

    views = {
        str(row[0]) for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'view'"
        )
    }
    operation_columns = {
        str(row[1]) for row in conn.execute("PRAGMA table_info(operation_records)")
    }
    if "error_detail" in operation_columns and "run_detail" in operation_columns:
        raise RuntimeError("operation_detail_columns_conflict")
    conversation_sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'hr_conversations'"
    ).fetchone()
    conversation_sql = str(conversation_sql_row[0] or "") if conversation_sql_row else ""
    has_legacy_unique = bool(re.search(
        r"UNIQUE\s*\(\s*platform\s*,\s*contact_name\s*,\s*job_id\s*\)",
        conversation_sql,
        re.IGNORECASE,
    ))
    return {
        "pending_view": "vw_pending_conversations" in views,
        "error_detail_column": "error_detail" in operation_columns,
        "conversation_unique_constraint": has_legacy_unique,
    }


def _table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """读取现有业务表行数，迁移前后用于证明结构调整保留数据。"""

    names = [str(row[0]) for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    )]
    return {name: int(conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]) for name in names}


def _execute_schema(conn: sqlite3.Connection) -> None:
    """在当前事务中执行共享 schema，重建所需索引与视图。"""

    pending = ""
    for line in SCHEMA_PATH.read_text(encoding="utf-8").splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            statement = pending.strip()
            pending = ""
            if statement:
                conn.execute(statement)
    if pending.strip():
        raise RuntimeError("schema_statement_incomplete")


def apply_schema_structure(conn: sqlite3.Connection) -> dict[str, Any]:
    """按 12 步表迁移顺序清理视图/列/约束并重建索引和视图。"""

    plan = plan_schema_structure(conn)
    before = _table_counts(conn)
    if not any(plan.values()):
        return {"changed": False, "before": before, "after": before}

    conversation_ddl = re.search(
        r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+hr_conversations\s*\(.*?\);",
        SCHEMA_PATH.read_text(encoding="utf-8"),
        re.IGNORECASE | re.DOTALL,
    )
    if plan["conversation_unique_constraint"] and conversation_ddl is None:
        raise RuntimeError("conversation_schema_missing")

    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        with transaction(conn):
            conn.execute("DROP VIEW IF EXISTS vw_pending_conversations")
            conn.execute("DROP VIEW IF EXISTS vw_operation_summary")
            if plan["error_detail_column"]:
                conn.execute(
                    "ALTER TABLE operation_records RENAME COLUMN error_detail TO run_detail"
                )
            if plan["conversation_unique_constraint"]:
                ddl = conversation_ddl.group(0).replace(
                    "CREATE TABLE IF NOT EXISTS hr_conversations",
                    "CREATE TABLE hr_conversations_new",
                    1,
                )
                conn.execute(ddl)
                columns = [str(row[1]) for row in conn.execute("PRAGMA table_info(hr_conversations)")]
                column_list = ", ".join(f'"{column}"' for column in columns)
                conn.execute(
                    f"INSERT INTO hr_conversations_new ({column_list}) "
                    f"SELECT {column_list} FROM hr_conversations"
                )
                conn.execute("DROP TABLE hr_conversations")
                conn.execute(
                    "ALTER TABLE hr_conversations_new RENAME TO hr_conversations"
                )
            _execute_schema(conn)
    finally:
        conn.execute("PRAGMA foreign_keys = ON")

    after = _table_counts(conn)
    return {"changed": True, "before": before, "after": after}


def _schema_objects_missing(conn: sqlite3.Connection) -> list[str]:
    """返回共享 schema 中尚未创建的命名表、索引和视图。"""

    expected = set(_SCHEMA_OBJECT_RE.findall(SCHEMA_PATH.read_text(encoding="utf-8")))
    actual = {
        str(row[0]) for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
        )
    }
    return sorted(expected - actual)


def _integrity(conn: sqlite3.Connection) -> str:
    """执行 SQLite 完整性检查，并拒绝任何非 ok 结果。"""

    results = [str(row[0]) for row in conn.execute("PRAGMA integrity_check")]
    if results != ["ok"]:
        raise RuntimeError("integrity_check_failed")
    return "ok"


def apply_operation_counts(conn: sqlite3.Connection) -> int:
    """按本 operation 的决定行回填 action_count/decisions_count。"""

    mismatched = plan_operation_counts(conn)["mismatched"]
    if mismatched:
        conn.execute(
            """UPDATE operation_records SET
                 action_count = (SELECT COUNT(*) FROM workflow_decisions w
                                 WHERE w.operation_id = operation_records.operation_id
                                   AND w.action_taken = 1),
                 decisions_count = (SELECT COUNT(*) FROM workflow_decisions w
                                    WHERE w.operation_id = operation_records.operation_id)"""
        )
    return mismatched


def _default_db_path() -> Path:
    """读取 .env 的 DB_PATH；失败时回退到本地默认路径。"""

    try:
        from config import load_settings

        return Path(load_settings().db_path)
    except Exception:  # noqa: BLE001 - 仅用于 CLI 默认值
        return Path("data/job_agent.sqlite3")


def _backup(path: Path) -> Path:
    """写入前把整库复制到忽略的验收目录，返回备份路径。"""

    stamp = now_local().strftime("%Y%m%d-%H%M%S")
    target = path.parent / "acceptance" / f"backup-db-migrate-{stamp}.sqlite3"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, target)
    return target


def run(path: Path, *, apply: bool) -> dict[str, Any]:
    """执行预演或正式迁移，返回脱敏摘要。"""

    if not path.exists():
        return {"status": "missing", "db": path.name}
    conn = open_db(path, initialize=False, create=False)
    try:
        summary: dict[str, Any] = {
            "status": "applied" if apply else "dry_run",
            "timestamps": plan_timestamps(conn),
            "message_keys": plan_message_keys(conn),
            "conversations": plan_conversations(conn),
            "operation_counts": plan_operation_counts(conn),
            "schema_structure": plan_schema_structure(conn),
            "schema_objects_missing": _schema_objects_missing(conn),
        }
        if not apply:
            return summary

        data_changes = (
            sum(summary["timestamps"].values())
            + summary["message_keys"]["messages"]
            + summary["conversations"]["groups"]
            + summary["operation_counts"]["mismatched"]
        )
        structure_changes = any(summary["schema_structure"].values())
        missing_objects = bool(summary["schema_objects_missing"])
        if not data_changes and not structure_changes and not missing_objects:
            summary["status"] = "no_op"
            return summary

        backup = _backup(path)
        summary["integrity_baseline"] = _integrity(conn)
        baseline_foreign_keys = [tuple(row) for row in conn.execute("PRAGMA foreign_key_check")]
        if baseline_foreign_keys:
            raise RuntimeError("foreign_key_baseline_failed")
        summary["foreign_key_baseline_violations"] = 0
        schema_counts = apply_schema_structure(conn)
        if not schema_counts["changed"] and missing_objects:
            conn.execute("BEGIN IMMEDIATE")
            with transaction(conn):
                _execute_schema(conn)
        with transaction(conn):
            summary["timestamps_changed"] = apply_timestamps(conn)
            summary["message_keys_changed"] = apply_message_keys(conn)
            summary["conversations_applied"] = apply_conversations(conn)
            summary["operation_counts_changed"] = apply_operation_counts(conn)
        summary["schema_counts"] = schema_counts
        summary["integrity_check"] = _integrity(conn)
        foreign_key_rows = [tuple(row) for row in conn.execute("PRAGMA foreign_key_check")]
        if foreign_key_rows:
            raise RuntimeError("foreign_key_check_failed")
        summary["foreign_key_violations"] = 0
        from scripts.init_database import validate_schema

        if not validate_schema(path):
            raise RuntimeError("schema_validation_failed")
        summary["validate_schema"] = True
        summary["backup"] = str(backup.relative_to(REPO_ROOT)) if backup.is_relative_to(REPO_ROOT) else backup.name
        return summary
    finally:
        conn.close()


def main(argv: Iterable[str] | None = None) -> int:
    """解析参数并输出单行 JSON；写入失败返回非零。"""

    parser = argparse.ArgumentParser(description="迁移 job-agent 业务库（默认只读预演）")
    parser.add_argument("--db", default=str(_default_db_path()), help="业务库路径")
    parser.add_argument("--apply", action="store_true", help="真正写入；写入前自动备份")
    args = parser.parse_args(argv)
    try:
        result = run(Path(args.db), apply=bool(args.apply))
    except Exception as error:  # noqa: BLE001 - CLI 只输出稳定原因
        print(json.dumps({"status": "failed", "reason": type(error).__name__}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
