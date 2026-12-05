# scripts/ 目录指南

## 目录职责

提供项目工具脚本，不作为运行时模块。当前用于 skill 的同步与索引生成。

## 当前结构

- `sync_skills.py`：将 `skills/<name>/SKILL.md` 同步到 `.claude/skills/` 和 `.agents/skills/`，并生成三处 `index.json`。
- `AGENTS.md`：本目录索引。
- `CLAUDE.md`：仅转引本文件。

## 入口与接口

```bash
python scripts/sync_skills.py sync              # 同步所有 skill
python scripts/sync_skills.py list              # 列出所有 skill
python scripts/sync_skills.py sync-claude NAME  # 仅同步到 .claude
python scripts/sync_skills.py sync-codex NAME   # 仅同步到 .agents
```

## 已知限制

- 同步脚本不追踪文件删除；删除 skill 后需手动清理三处副本和索引。
- 项目当前没有数据库初始化脚本或 `schema.sql`，不要按旧文档调用不存在的入口。

## 同步维护要求

新增、删除、改名或移动脚本时，同步更新本文件及根目录 `AGENTS.md` 索引。
