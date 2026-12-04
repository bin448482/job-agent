# doctor/ 目录指南

## 目录职责

承载诊断工具集，包括 ADB 检查、数据库连接检查、工作流/trace 诊断。为本地开发和生产环境提供系统状态和故障排查功能。

## 当前结构

- `adb_check.py`：ADB 诊断模块，提供 ADB 版本检查、设备连接清单、绑定状态验证（D0 doctor 功能）。
- `database_check.py`：数据库诊断模块，提供连接检查、表结构验证、数据一致性检查。
- `workflow_check.py`：工作流和 trace 诊断模块，支持 operation_id 追踪、trace 链路诊断、执行日志分析。
- `__init__.py`：诊断报告类型导出。
- `AGENTS.md`：本目录职责和文件索引。
- `CLAUDE.md`：仅转引本文件。

## 入口与接口

由 `cli/commands/doctor.py` 调用诊断模块；返回诊断报告对象（包含检查项、结果、错误和建议）。暴露 `DiagnosisReport` 和各检查函数。

## 验证方式

本地测试命令 `python -m cli doctor status`；或通过对应单元测试 `python -m unittest discover -s tests/test_doctor -v`。

## 已知限制

诊断功能仅读取系统状态，不修改配置或数据。ADB 诊断依赖本地 Platform-Tools；数据库诊断假设 SQLite 连接可达。

## 同步维护要求

新增、删除、改名或移动本目录文件时同步更新本索引及根目录 `AGENTS.md`；诊断项或返回格式变化时同步更新本文件。
