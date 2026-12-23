"""为 BOSS 工作流提供同步 LangGraph 的持久化检查点基座。

本模块只负责 LangGraph 依赖装配、按业务库隔离检查点文件、同步执行边界以及
已关闭 operation 的检查点回收，不持有设备、模型或业务顺序。具体业务图由
调用方在 ``workflows.boss`` 下提供。
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Iterator

from database.models import LOCAL_TZ, now_local
from langgraph.checkpoint.sqlite import SqliteSaver


CHECKPOINT_SUFFIX = ".lg-checkpoints.sqlite3"
_CHECKPOINT_TABLES = frozenset({"checkpoints", "writes"})


def checkpoint_path(business_db_path: str | Path) -> Path:
    """返回与业务库一一对应的检查点文件路径，避免不同验收库共享线程。"""

    if business_db_path is None:
        raise ValueError("business db path is required")
    db_path = Path(business_db_path).expanduser()
    if str(db_path) == ":memory:":
        raise ValueError("business db must be a file path")
    resolved = db_path.resolve()
    return resolved.with_name(resolved.name + CHECKPOINT_SUFFIX)


@contextmanager
def checkpoint_session(
    business_db_path: str | Path,
) -> Iterator[SqliteSaver]:
    """打开业务库专属的同步 SQLite checkpointer，并在离开时关闭连接。"""

    path = checkpoint_path(business_db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(path), check_same_thread=False, timeout=5.0)
    try:
        saver = SqliteSaver(connection)
        saver.setup()
        yield saver
    finally:
        connection.close()


def graph_config(thread_id: str, *, recursion_limit: int = 25) -> dict[str, Any]:
    """构造同步执行配置；每个批次只使用持久根 operation 作为线程。"""

    if not isinstance(thread_id, str) or not thread_id.strip():
        raise ValueError("thread_id must be a non-empty string")
    if type(recursion_limit) is not int or recursion_limit <= 0:
        raise ValueError("recursion_limit must be a positive integer")
    return {
        "configurable": {"thread_id": thread_id},
        "recursion_limit": recursion_limit,
    }


def closed_operation_threads(
    business_db_path: str | Path,
    *,
    keep_days: int = 0,
) -> list[str]:
    """返回业务库中已写终态的 operation id，用作检查点线程回收范围。

    ``keep_days`` 为 0 时回收全部已关闭 operation；大于 0 时只回收
    ``ended_at`` 早于该天数的记录。开放或暂停（``final_status`` 为空或
    ``paused``）的 operation 及其检查点永远保留，供暂停恢复继续使用。
    """

    if type(keep_days) is not int or keep_days < 0:
        raise ValueError("keep_days must be a non-negative integer")
    path = Path(business_db_path).expanduser().resolve()
    if not path.exists():
        return []
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5.0)
    try:
        rows = connection.execute(
            "SELECT operation_id, ended_at FROM operation_records"
            " WHERE final_status IS NOT NULL AND final_status != 'paused'"
        ).fetchall()
    finally:
        connection.close()
    if keep_days == 0:
        return [str(row[0]) for row in rows if row[0]]
    cutoff = now_local() - timedelta(days=keep_days)
    result = []
    for operation_id, ended_at in rows:
        if not operation_id or not ended_at:
            continue
        try:
            recorded = datetime.fromisoformat(str(ended_at).replace("Z", "+00:00"))
        except ValueError:
            continue
        if recorded.tzinfo is None:
            recorded = recorded.replace(tzinfo=LOCAL_TZ)
        if recorded < cutoff:
            result.append(str(operation_id))
    return result


def prune_checkpoint_threads(
    checkpoint_db: str | Path,
    thread_ids: Iterable[str],
) -> int:
    """删除指定线程的 LangGraph 检查点与写入，返回删除的 checkpoint 行数。"""

    path = Path(checkpoint_db)
    if not path.exists():
        return 0
    targets = sorted({item for item in thread_ids if isinstance(item, str) and item})
    if not targets:
        return 0
    connection = sqlite3.connect(str(path), timeout=5.0)
    try:
        tables = {
            str(row[0]) for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        if not _CHECKPOINT_TABLES.issubset(tables):
            return 0
        connection.execute("BEGIN IMMEDIATE")
        removed = 0
        for thread_id in targets:
            removed += int(connection.execute(
                "SELECT COUNT(*) FROM checkpoints WHERE thread_id = ?", (thread_id,)
            ).fetchone()[0])
            connection.execute("DELETE FROM writes WHERE thread_id = ?", (thread_id,))
            connection.execute("DELETE FROM checkpoints WHERE thread_id = ?", (thread_id,))
        connection.commit()
        return removed
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def count_checkpoint_rows(checkpoint_db: str | Path, thread_ids: Iterable[str]) -> int:
    """统计指定线程当前存在的 checkpoint 行数，用于只读预演。"""

    path = Path(checkpoint_db)
    if not path.exists():
        return 0
    targets = sorted({item for item in thread_ids if isinstance(item, str) and item})
    if not targets:
        return 0
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5.0)
    try:
        tables = {
            str(row[0]) for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        if "checkpoints" not in tables:
            return 0
        placeholders = ",".join("?" for _ in targets)
        return int(connection.execute(
            f"SELECT COUNT(*) FROM checkpoints WHERE thread_id IN ({placeholders})",
            tuple(targets),
        ).fetchone()[0])
    finally:
        connection.close()


def prune_closed_threads(
    business_db_path: str | Path,
    *,
    keep_days: int = 0,
    apply: bool = False,
    vacuum: bool = False,
) -> dict[str, Any]:
    """按业务库终态回收检查点线程；默认只返回预演计数，不删除。"""

    thread_ids = closed_operation_threads(business_db_path, keep_days=keep_days)
    path = checkpoint_path(business_db_path)
    matched = count_checkpoint_rows(path, thread_ids)
    removed = 0
    if apply:
        removed = prune_checkpoint_threads(path, thread_ids)
        if vacuum and path.exists():
            connection = sqlite3.connect(str(path), timeout=5.0)
            try:
                connection.execute("VACUUM")
            finally:
                connection.close()
    return {
        "threads": len(thread_ids),
        "checkpoints_matched": matched,
        "checkpoints_removed": removed,
        "applied": bool(apply),
        "vacuumed": bool(apply and vacuum),
        "checkpoint_db": path.name,
    }


__all__ = [
    "CHECKPOINT_SUFFIX",
    "checkpoint_path",
    "checkpoint_session",
    "closed_operation_threads",
    "count_checkpoint_rows",
    "graph_config",
    "prune_checkpoint_threads",
    "prune_closed_threads",
]
