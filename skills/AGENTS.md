# skills/ 目录指南

项目 skill 管理目录。

## 目录结构

- `job-agent-quick-reference.md` — BOSS action 操作指南与数据库模型查询
- `index.json` — skill 索引（自动生成）
- `AGENTS.md` — 本目录管理指南

## 管理规则

1. **主目录 `skills/`**：所有 skill 源文件存放地
2. **`.claude/skills/`**：Claude agent 使用的 skill（同步自 `skills/`）
3. **`.agents/skills/`**：Codex agent 使用的 skill（同步自 `skills/`）

## 同步工作流

```
编辑 skills/*.md
        ↓
运行: python scripts/sync_skills.py sync
        ↓
更新 .claude/skills/ 和 .agents/skills/
        ↓
更新 index.json
```

## 新增 Skill

1. 在 `skills/` 中创建 `{name}.md`
2. 在文件顶部添加 YAML 前言（见下方模板）
3. 运行 `python scripts/sync_skills.py sync` 自动同步到所有 agent 目录
4. 提交变更：skill 文件 + index.json + 两个 agent 目录下的副本

## Skill YAML 模板

```yaml
---
id: skill-id
name: Skill 名称
description: 一句话说明这个 skill 的用途
tags:
  - tag1
  - tag2
supports:
  - claude
  - codex
---

# 正文（Markdown）
...
```

## Skill 检查清单

- [ ] 文件名是 `{id}.md` 格式
- [ ] YAML 前言包含 `id` / `name` / `description` / `supports`
- [ ] `supports` 包含 `claude` 和 `codex`（或按需指定）
- [ ] 内容清晰明确，包含快速参考和常见用法
- [ ] 链接使用相对路径（如 `docs/`、`scripts/`）
- [ ] 编写后运行 `python scripts/sync_skills.py sync` 同步
- [ ] Git 提交时包含 skill 文件、index.json、两个 agent 目录副本

## 现有 Skill

| ID | 名称 | 用途 |
|----|------|------|
| `job-agent-quick-reference` | Job-Agent 快速参考 | BOSS action 和数据库模型查询 |

## 同步脚本说明

位置：`scripts/sync_skills.py`

用法：
```bash
python scripts/sync_skills.py sync              # 同步所有 skill
python scripts/sync_skills.py list              # 列出所有 skill
python scripts/sync_skills.py sync-claude NAME  # 仅同步到 .claude
python scripts/sync_skills.py sync-codex NAME   # 仅同步到 .agents
```
