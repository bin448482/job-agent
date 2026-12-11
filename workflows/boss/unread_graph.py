"""兼容入口：转出未读 HR 图拆分后的实现符号。"""

from .unread.helpers import *
from .unread.state import *
from .unread.runtime import _UnreadRuntime
from .unread.nodes import _UnreadGraphNodes
from .unread.routes import *
from .unread.graph import *

# Keep module-level monkeypatches used by existing workflow tests visible to moved code.
import sys as _sys
from types import ModuleType as _ModuleType

class _UnreadGraphShimModule(_ModuleType):
    """Forward compatibility patches to the implementation module globals."""

    def __setattr__(self, name, value):
        super().__setattr__(name, value)
        for module_name in (
            "workflows.boss.unread.helpers", "workflows.boss.unread.runtime",
            "workflows.boss.unread.nodes_base", "workflows.boss.unread.nodes_entry",
            "workflows.boss.unread.nodes_capture", "workflows.boss.unread.nodes_actions", "workflows.boss.unread.nodes_reply",
            "workflows.boss.unread.nodes_exit", "workflows.boss.unread.routes",
            "workflows.boss.unread.graph",
        ):
            module = _sys.modules.get(module_name)
            if module is not None and hasattr(module, name):
                setattr(module, name, value)

_sys.modules[__name__].__class__ = _UnreadGraphShimModule

__all__ = [
    "UNREAD_GRAPH_WORKFLOW_ID",
    "UnreadGraphState",
    "build_unread_graph",
    "run_unread_graph",
]
