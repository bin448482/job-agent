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
    ChatShortcutResult,
    ClickableCandidate,
    DeleteConversationResult,
    DialogAcknowledgmentResult,
    JobsSource,
    ListPage,
    NavigationTarget,
    PageKind,
    PageState,
    RecoveryEvidence,
)
from .recovery import DISMISS_LABELS, dialog_candidates, is_dismiss_label

__all__ = [
    "BossActionError",
    "BossActions",
    "ChatShortcutResult",
    "ClickableCandidate",
    "ConversationFilter",
    "ConversationFilterMode",
    "ConversationKind",
    "ConversationRef",
    "ConversationStartResult",
    "ConversationSummary",
    "ConversationView",
    "DeleteConversationResult",
    "DialogAcknowledgmentResult",
    "DISMISS_LABELS",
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
    "dialog_candidates",
    "is_dismiss_label",
]
