"""未读工作流 CLI 共用的启动预检与既有 SQLite 健康校验辅助。"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Callable

from config.settings import Settings


_REQUIRED_TABLES = frozenset({
    "jobs", "job_listing_aliases", "job_discoveries", "hr_conversations",
    "hr_messages", "operation_records", "workflow_decisions",
})


def run_shared_preflight(
    settings: Settings, profile_arg: Any,
) -> tuple[Any | None, str | None, tuple[str, ...] | None]:
    """执行共享配置/画像/提示词/隐私预检并加载画像。

    返回 ``(profile, 失败原因码, 阻断码)``；成功时失败原因码为 None，非预检
    阻断失败时阻断码为 None，由调用方按自身 JSON 字段与退出码输出。
    """

    root = Path.cwd().resolve()
    from ._profile_store import default_profile_path, resolve_path

    profile_path = resolve_path(profile_arg, default_profile_path())
    try:
        from llm.preflight import check_llm_preflight, load_profile

        preflight = check_llm_preflight(
            settings,
            profile_path,
            repo_root=root,
            prompt_dir=root / "llm" / "prompts",
            env_path=root / ".env",
            probe=True,
        )
    except Exception:
        return None, "preflight_unavailable", None
    if not preflight.ok:
        return None, "preflight_failed", tuple(preflight.blocking_codes)
    loaded = load_profile(profile_path)
    if not loaded.valid or loaded.profile is None:
        return None, loaded.error_code or "profile_invalid", None
    from llm.preferences import attach_preferences_for_profile

    try:
        profile = attach_preferences_for_profile(loaded.profile, root)
    except ValueError as error:
        return None, str(error), None
    return profile, None, None


def check_existing_database(
    db_path: str | Path, *, open_db: Callable[..., Any],
) -> tuple[Any | None, str | None]:
    """打开既有业务库并校验 ``quick_check`` 与七表完整性。

    返回 ``(connection, 失败原因码)``，成功时失败原因码为 None。``open_db``
    由调用模块注入以保留其模块级 patch 目标；失败仍返回已打开连接，供调用方
    原有 ``finally`` 关闭。
    """

    connection = None
    try:
        connection = open_db(db_path, initialize=False, create=False)
        integrity = connection.execute("PRAGMA quick_check").fetchall()
        tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
    except (OSError, sqlite3.Error, ValueError):
        return connection, "database_unavailable"
    if len(integrity) != 1 or integrity[0][0] != "ok":
        return connection, "database_unavailable"
    if not _REQUIRED_TABLES.issubset(tables):
        return connection, "database_schema_invalid"
    return connection, None
