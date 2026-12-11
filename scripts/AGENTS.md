# scripts/ 目录指南

## 目录职责

提供项目工具脚本和配置，不作为运行时模块。支持数据库初始化、数据迁移、开发工具等一次性或管理员级操作。

## 当前结构

- `init_database.py`：数据库初始化脚本，通过 `database.queries.SCHEMA_PATH` 读取运行时的 `database/schema.sql`，创建表、索引和视图。`validate_schema` 供 doctor 以只读连接核对所需表、列、显式索引、视图及未读工作流的 capture 主体约束。
- `sync_skills.py`：skill 同步脚本，将 skills/ 中的 skill 源文件同步到 .claude/skills/ 和 .agents/skills/；生成 index.json。
- `replay_gate.py`：运行回放测试子集或全量测试，并支持按暂存文件筛选提交前门禁。
- `install_git_hooks.py`：安装或移除本地回放 pre-commit 钩子，支持指定 hooks 目录。
- `AGENTS.md`：本目录职责和文件索引。
- `CLAUDE.md`：仅转引本文件。

## 入口与接口

**数据库初始化：**
```bash
python scripts/init_database.py --db <path>
python scripts/init_database.py --help
```
省略 `--db` 时使用 `.env` 的 `DB_PATH`（未配置则为 `data/job_agent.sqlite3`）。

**Skill 同步：**
```bash
python scripts/sync_skills.py sync              # 同步所有 skill 到 .claude 和 .agents
python scripts/sync_skills.py list              # 列出所有 skill
python scripts/sync_skills.py sync-claude NAME  # 仅同步到 .claude
python scripts/sync_skills.py sync-codex NAME   # 仅同步到 .agents
```

Skill 源文件位于 `skills/` 目录；同步后自动在 `.claude/skills/` 和 `.agents/skills/` 生成副本和 `index.json`。

## 已知限制

脚本仅支持 SQLite；暂不支持数据库迁移工具，表结构变化由人工审核和脚本更新。初始化是幂等的，重复执行不改变已有数据。

Skill 同步脚本在执行后自动生成 `index.json`，但不追踪文件删除（若删除 skill，需手动删除副本）。

## 同步维护要求

新增脚本时更新本索引及根目录 `AGENTS.md`；数据库 schema 变化时同步更新 database/schema.sql 和初始化脚本；删除脚本时更新本索引。

新增 skill 时：
1. 在 `skills/` 中创建 `.md` 文件（需包含 YAML 前言）
2. 运行 `python scripts/sync_skills.py sync` 自动同步
3. Git 提交 skill 源文件、index.json 和两个 agent 目录下的副本
