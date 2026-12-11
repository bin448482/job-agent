"""仅保留 CLI 共用的会话键解析。"""

from __future__ import annotations

import sqlite3


def _resolve_conversation_key(conn: sqlite3.Connection, value: str) -> str | None:
    """把会话键或 item_id 解析为已保存的 BOSS 会话键，取不到返回 None。"""

    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    row = conn.execute(
        "SELECT conversation_key FROM hr_conversations WHERE conversation_key = ? AND platform = 'boss'",
        (value,),
    ).fetchone()
    if row is not None:
        return str(row["conversation_key"])
    try:
        from database.queries import get_inbox_item

        item = get_inbox_item(conn, value)
    except Exception:
        item = None
    if isinstance(item, dict):
        key = item.get("conversation_key")
        if isinstance(key, str) and key:
            return key
    return None
