# workflows/ 目录指南

## 目录职责

承载通用工作流处理层，实现工作流调度和决策逻辑，支持 Codex/Claude Code/OpenCode 本地调用和未来 Orca 对接。连接动作层（actions）与外部决策系统。

## 当前结构

- `handlers.py`：工作流 ID → 执行逻辑的 API 入口，定义 `workflow_*` 函数。
- `decision.py`：决策处理模块，实现决策→授权→执行三段式流程。
- `__init__.py`：公共导出，暴露工作流入口和结果类型。
- `AGENTS.md`：本目录职责和文件索引。
- `CLAUDE.md`：仅转引本文件。

## 入口与接口

从 `workflows` 导入 `workflow_*` 函数族（如 `workflow_handle_unread_hr`）及 `Result` 对象。调用方提供工作流 ID、平台标识和参数；返回 `Result` 包含执行状态、结果数据和错误信息。

## 验证方式

在仓库根目录运行 `python -m unittest discover -s tests/test_workflows -v`。

## 已知限制

决策逻辑由外部提供，本模块不内置决策算法。Orca 对接预留但暂不实现。工作流执行上下文（operation_id、trace）由调用方传入。

## 同步维护要求

新增、删除、改名或移动本目录文件时同步更新本索引及根目录 `AGENTS.md`；工作流入口或返回类型变化时同步更新本文件。
