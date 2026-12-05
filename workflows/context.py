"""保存一次职位批次运行共享的数据库、操作 ID 和总时间预算。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
import sqlite3


@dataclass
class RunContext:
    """提供工作流跨动作共享的 SQLite 连接与单调时钟截止时间。"""

    connection: sqlite3.Connection
    operation_id: str
    max_seconds: int
    timeout_s: float = 45.0
    started_monotonic: float = field(default_factory=time.monotonic)

    def remaining_seconds(self) -> float:
        """返回本次操作剩余总预算，预算耗尽时返回零。"""

        return max(0.0, self.max_seconds - (time.monotonic() - self.started_monotonic))

    def now_local(self) -> str:
        """生成带本机时区的 ISO 时间，用于自然日额度和冷却核算。"""

        return datetime.now().astimezone().isoformat(timespec="seconds")
