"""保存一次职位批次运行共享的数据库、操作 ID 和总时间预算。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
import sqlite3
from typing import Mapping

from database.models import now_local_iso


@dataclass
class RunContext:
    """提供工作流跨动作共享的 SQLite 连接与单调时钟截止时间。"""

    connection: sqlite3.Connection
    operation_id: str
    max_seconds: int | None
    timeout_s: float = 45.0
    started_monotonic: float = field(default_factory=time.monotonic)
    authorization_sources: Mapping[str, str] = field(default_factory=dict)

    def authorization_source(self, name: str, authorized: bool) -> str:
        """按 CLI 授权快照返回审计来源；未知来源不推断为用户授权。"""

        if not authorized:
            return "none"
        source = self.authorization_sources.get(name, "none")
        return source if source in {"user_explicit", "policy_default"} else "none"

    def remaining_seconds(self) -> float:
        """返回本次操作剩余总预算；无总时效（None）时返回无限，耗尽返回零。"""

        if self.max_seconds is None:
            return float("inf")
        return max(0.0, self.max_seconds - (time.monotonic() - self.started_monotonic))

    def now_local(self) -> str:
        """生成统一 +08:00 的 ISO 时间，用于自然日额度和冷却核算。"""

        return now_local_iso()
