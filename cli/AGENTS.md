# cli/ 目录指南

## 目录职责

提供本地开发和测试的命令行入口，调用 workflows 和 doctor 进行工作流执行、诊断、数据查询。是开发者和本地测试的交互界面。

## 当前结构

- `main.py`：argparse 命令路由和入口，定义命令行参数解析逻辑。
- `commands/`：命令实现模块
  - `__init__.py`：命令导出
  - `workflow.py`：执行 workflow 命令，调用 workflows 模块
  - `doctor.py`：诊断命令，调用 doctor 模块
  - `query.py`：数据库查询命令，调用 database 模块
- `__init__.py`：公共导出。
- `AGENTS.md`：本目录职责和文件索引。
- `CLAUDE.md`：仅转引本文件。

## 入口与接口

命令行入口：`python -m cli <command> <args>`，例如 `python -m cli workflow handle_unread_hr --platform boss`、`python -m cli doctor status`。

## 验证方式

本地测试命令示例：`python -m cli --help`、`python -m cli doctor status`；或通过对应单元测试 `python -m unittest discover -s tests/test_cli -v`。

## 已知限制

本地测试工具，不用于生产环境。Orca 对接由外部 agent 层负责，不在此实现。假设 device/ 和 workflows/ 已初始化。

## 同步维护要求

新增、删除、改名或移动本目录文件或子命令时同步更新本索引及根目录 `AGENTS.md`；命令接口或参数格式变化时同步更新本文件。
