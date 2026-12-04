"""导出业务动作协议及结构化结果；平台实现与工厂待依赖就绪后提供。"""

from .common import ActionError, ActionResult, HRAction, JobAction

__all__ = ["ActionError", "ActionResult", "HRAction", "JobAction"]
