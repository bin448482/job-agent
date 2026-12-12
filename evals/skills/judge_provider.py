"""skill 评估的 rubric provider，复用 Promptfoo 现有独立评分实现。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "promptfoo"))
from judge_provider import call_api  # noqa: F401,E402

__all__ = ["call_api"]
