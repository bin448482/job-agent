# tests/ 目录指南

## 目录职责

承载项目的标准库 unittest 测试，使用合成数据验证模块行为。

## 当前结构

- `test_database/`：database 模块的 schema、模型、CRUD、查询和视图测试。
- `AGENTS.md`：本目录索引。
- `CLAUDE.md`：转引本文件。

## 验证方式

在仓库根目录运行 `python -m unittest discover -s tests/test_database -v`。

## 同步维护要求

新增、删除或移动测试目录和文件时同步更新本索引。
