# skills/ 目录指南

项目 skill 管理目录。

## 目录结构

- `job-agent-quick-reference/SKILL.md`：精简入口，包含触发条件、常用命令和参考索引。
- `job-agent-quick-reference/references/`：按需加载的详细参考（BOSS 动作、数据库、doctor、开发约定）。
- `job-agent-quick-reference/scripts/`：可执行辅助脚本（当前为 `doctor.py`）。
- `index.json`：skill 索引（自动生成）。
- `AGENTS.md`：本目录管理指南。

## 管理规则

1. **主目录 `skills/`**：所有 skill 源文件存放地，使用目录形式 `<name>/SKILL.md`。
2. **`.claude/skills/`**：Claude agent 使用的副本，从 `skills/` 同步。
3. **`.agents/skills/`**：Codex agent 使用的副本，从 `skills/` 同步。
4. 三处同名 skill 的内容必须一致；运行时入口指向同一套语义，不分叉正文。
5. 遵循 Agent Skills 开放标准的渐进披露：`SKILL.md` 保持精简（建议 <500 行），详细内容放 `references/`，可执行逻辑放 `scripts/`。
6. `name` 必须是小写字母、数字和连字符，且与目录名一致；`description` 必须说明“做什么”和“何时使用”。

## 同步工作流

```text
编辑 skills/<name>/SKILL.md、references/、scripts/
        ↓
运行: python scripts/sync_skills.py sync
        ↓
复制完整 skill 目录到 .claude/skills/<name>/ 和 .agents/skills/<name>/
        ↓
更新三处 index.json
```

## 新增 Skill

1. 在 `skills/` 中创建目录 `{name}/` 和文件 `{name}/SKILL.md`。
2. 在 `SKILL.md` 顶部添加 YAML 前言（见下方模板）。
3. 按需创建 `references/` 和 `scripts/`，并在 `SKILL.md` 中用相对路径说明何时读取/运行。
4. 运行 `python scripts/sync_skills.py sync` 同步到两个 agent 目录。
5. 提交变更：源目录（含 `references/`、`scripts/`）、两个 agent 目录副本、三处 `index.json`。

## Skill YAML 模板

```yaml
---
name: skill-id
description: 一句话说明做什么，并列出何时使用、用户可能提到的关键词。
metadata:
  author: job-agent
  version: "1.0"
---

# 正文：只保留每次都需要的最短流程
```

## Skill 检查清单

- [ ] 源文件路径是 `skills/{name}/SKILL.md`，`name` 与目录名一致
- [ ] YAML 前言包含 `name` / `description`；`description` 说明用途和触发场景
- [ ] `SKILL.md` 保持精简（建议 <500 行），详细内容拆到 `references/`
- [ ] 可执行辅助逻辑放在 `scripts/`，并注明依赖和错误信息
- [ ] 文件引用使用相对路径，且从 `SKILL.md` 出发不超过一层引用链
- [ ] 编写后运行 `python scripts/sync_skills.py sync` 同步
- [ ] Git 提交时包含源目录、两个 agent 目录副本和三处 `index.json`

## 现有 Skill

| ID | 名称 | 用途 |
|----|------|------|
| `job-agent-quick-reference` | Job-Agent 快速参考 | BOSS 动作、doctor 环境检查、数据库模型与查询 |

## 同步脚本说明

位置：`scripts/sync_skills.py`

用法：

```bash
python scripts/sync_skills.py sync              # 同步所有 skill
python scripts/sync_skills.py list              # 列出所有 skill
python scripts/sync_skills.py sync-claude NAME  # 仅同步到 .claude
python scripts/sync_skills.py sync-codex NAME   # 仅同步到 .agents
```
