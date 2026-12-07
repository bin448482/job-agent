"""把 CLI 工作流结果序列化为 stdout 单行 JSON，供各命令共享。"""

from __future__ import annotations

import json
from typing import Any


def emit_json(payload: dict[str, Any], exit_code: int) -> int:
    """以紧凑单行 JSON 写出脱敏结果并返回给定退出码。"""

    print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    return exit_code


__all__ = ["emit_json"]
