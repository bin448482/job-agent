"""导出 BOSS 业务动作的薄入口、页面类型和结构化错误。"""

from .actions import BossActions
from .jobs import JobDetail, JobRef, JobSummary
from .messages import (
    ConversationFilter,
    ConversationFilterMode,
    ConversationKind,
    ConversationRef,
    ConversationStartResult,
    ConversationSummary,
    ConversationView,
    Message,
    MessageDirection,
    MessageType,
    SendTextResult,
)
from .types import (
    BossActionError,
    ClickableCandidate,
    DialogAcknowledgmentResult,
    JobsSource,
    ListPage,
    NavigationTarget,
    PageKind,
    PageState,
    RecoveryEvidence,
)

__all__ = [
    "BossActionError",
    "BossActions",
    "ClickableCandidate",
    "ConversationFilter",
    "ConversationFilterMode",
    "ConversationKind",
    "ConversationRef",
    "ConversationStartResult",
    "ConversationSummary",
    "ConversationView",
    "DialogAcknowledgmentResult",
    "JobsSource",
    "JobDetail",
    "JobRef",
    "JobSummary",
    "ListPage",
    "Message",
    "MessageDirection",
    "MessageType",
    "SendTextResult",
    "NavigationTarget",
    "PageKind",
    "PageState",
    "RecoveryEvidence",
]
