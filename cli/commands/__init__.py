"""按需导出 CLI 子命令，避免诊断命令导入无关运行时依赖。"""

from importlib import import_module

__all__ = ["doctor_command", "run_doctor", "query_command", "workflow_command"]


def __getattr__(name: str):
    """Load the requested command handler without importing other command stacks."""
    modules = {
        "doctor_command": ".doctor",
        "run_doctor": ".doctor",
        "query_command": ".query",
        "workflow_command": ".workflow",
    }
    module_name = modules.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(module_name, __name__), name)
