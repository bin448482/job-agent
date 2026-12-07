"""为 BOSS 工作流提供同步 LangGraph 的持久化检查点基座。

本模块只负责 LangGraph 依赖装配、按业务库隔离检查点文件以及同步执行边界，
不持有设备、模型或业务顺序。具体业务图由调用方在 ``workflows.boss`` 下提供。
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from langgraph.checkpoint.sqlite import SqliteSaver


CHECKPOINT_SUFFIX = ".lg-checkpoints.sqlite3"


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


__all__ = ["CHECKPOINT_SUFFIX", "checkpoint_path", "checkpoint_session", "graph_config"]
