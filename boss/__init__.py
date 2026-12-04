"""导出 BOSS 业务动作的薄入口、页面类型和结构化错误。"""

from .actions import BossActions
from .types import BossActionError, JobsSource, NavigationTarget, PageKind, PageState

__all__ = [
    "BossActionError",
    "BossActions",
    "JobsSource",
    "NavigationTarget",
    "PageKind",
    "PageState",
]
