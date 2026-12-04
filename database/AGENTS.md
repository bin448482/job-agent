# database/ 目录指南

## 目录职责

承载数据模型、ORM 定义、查询接口、表结构和初始化脚本。为业务动作和工作流提供统一的数据访问层，支持 BOSS 和猎聘双平台数据存储。

## 当前结构

- `models.py`：数据类和 ORM 模型定义，包括求职投递、HR 沟通、职位、推荐等实体。
- `queries.py`：常用查询、视图逻辑和数据库操作接口。
- `schema.sql`：表结构定义（从 scripts/ 迁移）。
- `__init__.py`：公共导出，暴露模型和查询接口。
- `AGENTS.md`：本目录职责和文件索引。
- `CLAUDE.md`：仅转引本文件。

## 入口与接口

从 `database` 导入 `models` 和 `queries` 模块。数据库初始化通过 `python scripts/init_database.py --db <path>` 执行。

## 验证方式

在仓库根目录运行 `python -m unittest discover -s tests/test_database -v`；或通过 `python scripts/init_database.py` 验证表结构初始化成功。

## 已知限制

schema.sql 仅包含 D0–D2 表结构；D3–D4 表变化待最终设计确认后更新。暂不支持数据库迁移工具，表结构变化由人工审核。

## 同步维护要求

新增、删除、改名或移动本目录文件时同步更新本索引及根目录 `AGENTS.md`；表结构、查询接口或初始化流程变化时同步更新本文件及 schema.sql。
