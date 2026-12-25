"""为 scripts/ 下的数据库工具脚本提供共享的默认数据库路径解析。"""

from __future__ import annotations

from pathlib import Path


def default_db_path() -> Path:
    """读取 .env 的 DB_PATH；失败时回退到本地默认路径。"""

    try:
        from config import load_settings

        return Path(load_settings().db_path)
    except Exception:  # noqa: BLE001 - 仅用于 CLI 默认值
        return Path("data/job_agent.sqlite3")
