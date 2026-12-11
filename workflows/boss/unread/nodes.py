"""组合兼容接口，供现有图构建和调用方使用。"""

from .nodes_entry import _UnreadEntryNodes
from .nodes_capture import _UnreadCaptureNodes
from .nodes_actions import _UnreadActionNodes
from .nodes_reply import _UnreadReplyNodes
from .nodes_exit import _UnreadExitNodes
from .nodes_base import _UnreadNodeBase

class _UnreadGraphNodes(_UnreadEntryNodes, _UnreadCaptureNodes, _UnreadActionNodes, _UnreadReplyNodes, _UnreadExitNodes, _UnreadNodeBase):
    """Expose all graph node methods through the legacy node facade."""
