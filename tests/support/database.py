"""提供按当前 schema 序列化模板快速初始化测试 SQLite 文件库的夹具。"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from threading import Lock

from database import open_db
from database import queries as database_queries

__all__ = ["initialized_db", "schema_db"]

_TEMPLATE_LOCK = Lock()
_TEMPLATE_BYTES: bytes | None = None
_TEMPLATE_SOURCE: tuple[str, int | None, int | None] | None = None


def _schema_source() -> tuple[str, int | None, int | None]:
    """返回当前 SCHEMA_PATH 的缓存键，使 schema 路径或文件内容变化时重建模板。"""

    path = Path(database_queries.SCHEMA_PATH)
    try:
        stat = path.stat()
    except OSError:
        return (str(path), None, None)
    return (str(path), stat.st_mtime_ns, stat.st_size)


def schema_db() -> bytes:
    """返回进程内缓存的当前 schema 序列化字节模板。

    首次需要时经真实 `open_db(":memory:")` 执行当前 `SCHEMA_PATH` 并调用
    `serialize()` 生成；模板只缓存在内存，不写入静态文件，schema 来源变化时重建。
    """

    global _TEMPLATE_BYTES, _TEMPLATE_SOURCE
    source = _schema_source()
    with _TEMPLATE_LOCK:
        if _TEMPLATE_BYTES is None or _TEMPLATE_SOURCE != source:
            connection = open_db(":memory:")
            try:
                template = bytes(connection.serialize())
            finally:
                connection.close()
            _TEMPLATE_BYTES = template
            _TEMPLATE_SOURCE = source
        return _TEMPLATE_BYTES


def _new_file_target(path: str | os.PathLike[str]) -> Path | None:
    """仅在路径可安全独占新建时返回目标 Path，否则返回 None 触发回退。"""

    if isinstance(path, bytes) or not isinstance(path, (str, os.PathLike)):
        return None
    try:
        raw = os.fspath(path)
    except TypeError:
        return None
    if not isinstance(raw, str) or raw in {"", ":memory:"} or raw.startswith("file:"):
        return None
    try:
        target = Path(raw)
        if os.path.lexists(target):
            return None
        parent = target.parent
        if not parent.is_dir() or not os.access(parent, os.W_OK):
            return None
    except (OSError, TypeError, ValueError):
        return None
    return target


def _write_new_file(target: Path, template: bytes) -> None:
    """以独占新建方式写入 schema 模板；失败时清理本次创建的文件。"""

    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(target, flags, 0o666)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(template)
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def initialized_db(
    path: str | os.PathLike[str] = ":memory:",
    *,
    initialize: bool = True,
    create: bool = True,
    timeout: float = 5.0,
) -> sqlite3.Connection:
    """等价于 `open_db`，但新建普通文件库时直接写入当前 schema 序列化模板。

    快速路径仅在 `initialize=True`、`create=True` 且目标路径不存在、父目录存在
    且可写时启用：写入模板后调用 `open_db(path, initialize=False, create=False)`。
    内存库、已存在路径、目录、非法路径、写入或打开异常，以及任一开关关闭时，
    一律回退原 `open_db` 语义。
    """

    if initialize and create:
        target = _new_file_target(path)
        if target is not None:
            try:
                _write_new_file(target, schema_db())
                return open_db(target, initialize=False, create=False, timeout=timeout)
            except Exception:
                pass
    return open_db(path, initialize=initialize, create=create, timeout=timeout)
