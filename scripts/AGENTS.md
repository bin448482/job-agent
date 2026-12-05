# scripts/ 目录指南

## 目录职责

提供项目工具脚本和配置，不作为运行时模块。支持数据库初始化、数据迁移、开发工具等一次性或管理员级操作。

## 当前结构

- `init_database.py`：数据库初始化脚本，读取 schema.sql 创建表结构、索引和初始数据。
- `schema.sql`：表结构定义（已迁移到 database/schema.sql，此处保留对应关系说明）。
- `AGENTS.md`：本目录职责和文件索引。
- `CLAUDE.md`：仅转引本文件。

## 入口与接口

命令行执行：`python scripts/init_database.py --db <path>` 初始化数据库；`python scripts/init_database.py --help` 查看帮助。省略 `--db` 时使用 `.env` 的 `DB_PATH`（未配置则为 `data/job_agent.sqlite3`）。

## 已知限制

脚本仅支持 SQLite；暂不支持数据库迁移工具，表结构变化由人工审核和脚本更新。初始化是幂等的，重复执行不改变已有数据。

## 同步维护要求

新增脚本时更新本索引及根目录 `AGENTS.md`；数据库 schema 变化时同步更新 database/schema.sql 和初始化脚本；删除脚本时更新本索引。
