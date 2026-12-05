# Skill 管理与 Agent 配置指南

## 架构概览

job-agent 使用统一的 skill 管理：`skills/` 是唯一源目录，`.claude/skills/` 和 `.agents/skills/` 是同步副本。

```text
项目根目录
├── skills/                              ← 主 skill 源库
│   ├── job-agent-quick-reference/
│   │   ├── SKILL.md                     ← 精简入口
│   │   ├── references/                  ← 按需加载的详细资料
│   │   │   ├── boss-actions.md
│   │   │   ├── database.md
│   │   │   ├── doctor.md
│   │   │   └── development-conventions.md
│   │   └── scripts/                     ← 可执行辅助脚本
│   │       └── doctor.py
│   ├── AGENTS.md
│   └── index.json
│
├── .claude/                             ← Claude agent 配置
│   ├── CLAUDE.md                        @/AGENTS.md
│   └── skills/                          ← 与 skills/ 同步（含 references、scripts）
│       ├── AGENTS.md
│       ├── index.json
│       └── job-agent-quick-reference/
│
├── .agents/                             ← Codex agent 配置
│   ├── AGENTS.md
│   ├── CLAUDE.md                        @/AGENTS.md
│   └── skills/                          ← 与 skills/ 同步（含 references、scripts）
│       ├── AGENTS.md
│       ├── index.json
│       └── job-agent-quick-reference/
│
├── scripts/
│   └── sync_skills.py                   ← 同步脚本
│
├── AGENTS.md                            ← 全局规则
└── CLAUDE.md                            ← 转引 @AGENTS.md
```

## Skill 格式规范（Agent Skills 开放标准）

项目 skill 遵循 [Agent Skills](https://agentskills.io/specification) 开放标准，Claude Code 和 Codex 都支持该格式。

### 必需前言

`SKILL.md` 必须以 YAML 前言开头，至少包含：

```yaml
---
name: job-agent-quick-reference
description: job-agent 项目的快速参考，覆盖 BOSS B0-B3 动作、doctor 环境检查、数据库模型与查询。用户询问这些主题时使用。
---
```

| 字段 | 要求 |
|---|---|
| `name` | 必填。1–64 字符，仅小写字母、数字和连字符；不能以连字符开头/结尾，不能有连续连字符；必须与 skill 目录名一致。 |
| `description` | 必填。1–1024 字符，说明“做什么”和“何时使用”，前置关键触发词。 |
| `metadata` | 可选。字符串键值对；本项目的 `opencode/autoinvoke` 等扩展信息放这里。 |
| `compatibility` | 可选。环境要求，最多 500 字符；没有特殊依赖时不写。 |
| `allowed-tools` | 可选。预批准工具列表（实验性，跨客户端支持不一致）。 |

注意：旧文档中的 `id`、`tags`、`supports` 不是开放标准的必需字段。把这类信息放入 `metadata` 或正文；`name` 必须与目录名一致。

### 目录约定

```text
<skill-name>/
├── SKILL.md          # 必需：元数据 + 精简指令
├── references/       # 可选：按需读取的详细资料
├── scripts/          # 可选：可执行辅助脚本
└── assets/           # 可选：模板、图片、数据
```

- `SKILL.md` 是入口，保持精简；建议少于 500 行、约 5000 token。
- 详细内容拆到 `references/`，按主题分文件；单个 reference 保持聚焦。
- 可执行逻辑放 `scripts/`，脚本要自包含、注明依赖、错误信息可操作。
- 文件引用使用相对路径，例如 `[doctor 详细参考](references/doctor.md)`；从 `SKILL.md` 出发不超过一层引用链。

### 渐进披露

| 阶段 | 加载内容 | 目的 |
|---|---|---|
| 发现 | 所有 skill 的 `name` + `description` | 让 agent 判断是否相关 |
| 激活 | 被选中 skill 的完整 `SKILL.md` | 提供核心流程 |
| 执行 | 按需读取 `references/`、运行 `scripts/` | 只加载当前任务需要的细节 |

因此不要让 `SKILL.md` 承担全部文档；把“何时读取哪个文件”写清楚，比写“详见 references/”更有效。

### 客户端差异

- **Claude Code**：项目 skill 放 `.claude/skills/<name>/SKILL.md`；支持 `disable-model-invocation`、`allowed-tools`、`context: fork`、`agent`、`hooks`、`paths` 等扩展字段。
- **Codex**：项目 skill 放 `.agents/skills/<name>/SKILL.md`；读取仓库根到当前目录的 `.agents/skills`；可选 `agents/openai.yaml` 配置显示名、隐式调用策略和工具依赖。
- 两端都只依赖 `name` 和 `description` 做发现；项目通过 `scripts/sync_skills.py` 保持副本一致。

## 配置加载顺序

### Claude Agent

1. 根目录 `AGENTS.md` 和 `CLAUDE.md`（全局规则）。
2. `.claude/CLAUDE.md` → `@/AGENTS.md`。
3. `.claude/skills/` 下的 skill 由 Claude 运行时加载，不需要在 `CLAUDE.md` 中逐个 `@`。

### Codex Agent

1. 根目录 `AGENTS.md` 和 `CLAUDE.md`（全局规则）。
2. `.agents/CLAUDE.md` → `@/AGENTS.md`。
3. `.agents/skills/` 下的 skill 由 Codex 运行时加载。

> `CLAUDE.md` 只转引全局规则；skill 单独放在各自的 `skills/` 目录，避免把整份 skill 正文重复注入上下文。

## 使用方式

### Claude

```text
我想了解 B1 职位读取的所有方法
我需要查询 HRConversation 的字段说明
```

Claude 从 `.claude/skills/job-agent-quick-reference/SKILL.md` 读取快速参考。

### Codex

```text
使用 job-agent-quick-reference skill 查询 B2 发送消息的依赖
```

Codex 从 `.agents/skills/job-agent-quick-reference/SKILL.md` 读取同一份内容。

## Skill 同步工作流

### 新增 Skill

1. 创建源目录和入口文件：

   ```text
   skills/my-new-skill/SKILL.md
   ```

2. 在 `SKILL.md` 顶部添加 YAML 前言（`name` 与目录名一致）：

   ```yaml
   ---
   name: my-new-skill
   description: 一句话说明做什么，并列出何时使用、用户可能提到的关键词。
   metadata:
     author: job-agent
     version: "1.0"
   ---

   # 正文：只保留每次都需要的最短流程
   ```

3. 按需创建子目录：

   ```text
   skills/my-new-skill/references/*.md   # 详细资料，按主题拆分
   skills/my-new-skill/scripts/*.py      # 可执行脚本，自包含并处理错误
   ```

4. 在 `SKILL.md` 中用相对路径指向参考资料，并说明何时读取：

   ```markdown
   需要排查环境问题时，读取 [doctor 参考](references/doctor.md)。
   需要批量检查时，运行 `python scripts/check.py`。
   ```

5. 运行同步：

   ```bash
   python scripts/sync_skills.py sync
   ```

6. 自动生成：

   - `.claude/skills/my-new-skill/`（含 `SKILL.md`、`references/`、`scripts/`）
   - `.agents/skills/my-new-skill/`（同上）
   - `skills/index.json`
   - `.claude/skills/index.json`
   - `.agents/skills/index.json`

7. 提交源目录、两个副本目录和三处 `index.json`。

### 修改现有 Skill

1. 编辑源文件或子目录：

   ```text
   skills/job-agent-quick-reference/SKILL.md
   skills/job-agent-quick-reference/references/*.md
   skills/job-agent-quick-reference/scripts/*
   ```

2. 保持 `SKILL.md` 精简；新增细节优先放 `references/`，可复用逻辑放 `scripts/`。

3. 运行同步：

   ```bash
   python scripts/sync_skills.py sync
   ```

4. 检查三处 `SKILL.md`、`references/`、`scripts/` 和 `index.json` 一致后提交。

### Skill 检查清单

- [ ] 源文件路径是 `skills/{name}/SKILL.md`，且 `name` 与目录名一致
- [ ] YAML 前言包含 `name` / `description`，`description` 说明用途和触发场景
- [ ] `SKILL.md` 保持精简（建议 <500 行），细节在 `references/`
- [ ] `references/` 按主题拆分，引用使用相对路径且不超过一层
- [ ] `scripts/` 中的脚本自包含、错误信息明确、已实际运行验证
- [ ] 已运行 `python scripts/sync_skills.py sync`
- [ ] 提交源目录、两个副本目录和三处 `index.json`

## 命令参考

```bash
# 同步所有 skill
python scripts/sync_skills.py sync

# 列出所有 skill
python scripts/sync_skills.py list

# 仅同步到 Claude
python scripts/sync_skills.py sync-claude job-agent-quick-reference

# 仅同步到 Codex
python scripts/sync_skills.py sync-codex job-agent-quick-reference
```

## 目录说明

### `skills/` — 主 Skill 源库

- 职责：存放所有 skill 源定义，是唯一真相来源。
- 文件：`<name>/SKILL.md`、可选的 `<name>/references/` 和 `<name>/scripts/`、`index.json`、`AGENTS.md`。
- 维护：新增、修改、删除都在这里进行；不要直接编辑副本。

### `.claude/skills/` — Claude 使用的副本

- 从 `skills/` 同步。
- 包含 `AGENTS.md`、`index.json`，以及每个 skill 的完整目录（`SKILL.md`、`references/`、`scripts/`）。
- 下次同步会覆盖同名 skill 目录。

### `.agents/skills/` — Codex 使用的副本

- 从 `skills/` 同步。
- 结构与 `.claude/skills/` 一致。

### `scripts/sync_skills.py`

- 负责复制目录形式 skill、维护三处 `index.json`。
- 同时兼容旧的平面 `*.md` skill，但新 skill 统一使用 `<name>/SKILL.md`。

## 常见问题

### Q: Codex 怎样访问 skill？

A: Codex 从 `.agents/skills/` 读取；该目录由 `python scripts/sync_skills.py sync` 从 `skills/` 同步。

### Q: 修改 skill 后需要重新同步吗？

A: 需要。修改 `skills/<name>/SKILL.md` 后运行同步，否则两个 agent 目录仍是旧副本。

### Q: 能否为 Claude 和 Codex 创建不同的 skill？

A: 可以。按开放标准，两端都只依赖 `name` 和 `description` 发现 skill。若确需区分，可在同步后分别调整副本，或为特定客户端增加 `compatibility`、`allowed-tools` 等可选字段；但不要在两个副本里维护分叉的正文。

### Q: `id`、`tags`、`supports` 还要写吗？

A: 不必。它们不是 Agent Skills 开放标准的必需字段。把这类自定义信息放进 `metadata`；`name` 必须与目录名一致。旧文档中的模板已按标准更新。

### Q: 什么时候该拆 `references/`？

A: 当 `SKILL.md` 接近 500 行，或某段内容只在特定任务中需要时。把“何时读取哪个文件”写进 `SKILL.md`，比笼统写“详见 references/”更有效。

### Q: `scripts/` 里放什么？

A: 放可复用、需要确定性行为的可执行逻辑，例如重复的检查、解析、验证。优先写说明，只有在需要确定性或外部工具时才写脚本。

### Q: 能否手动编辑 `.claude/skills/` 或 `.agents/skills/`？

A: 不建议。它们是自动生成的副本，下次同步会覆盖；应编辑 `skills/` 中的源文件。

### Q: `index.json` 是做什么的？

A: 记录该目录下有哪些 skill，便于工具和脚本查询；由同步脚本生成。

### Q: 删除 skill 后怎样清理？

A: 删除 `skills/<name>/`，同时删除 `.claude/skills/<name>/` 和 `.agents/skills/<name>/`，再运行同步更新 `index.json`。

### Q: 旧的平面文件 `skills/<name>.md` 还能用吗？

A: 同步脚本仍兼容，但当前标准是目录形式 `<name>/SKILL.md`；新增 skill 不再使用平面文件。

## 参考来源

- Agent Skills 规范：<https://agentskills.io/specification>
- Agent Skills 最佳实践：<https://agentskills.io/skill-creation/best-practices>
- Claude Code Skills：<https://code.claude.com/docs/en/skills>
- OpenAI Codex Build skills：<https://developers.openai.com/codex/build-skills>

## 总结

| 位置 | 用途 | 维护方式 |
|---|---|---|
| `skills/` | 主 skill 源库 | 手动编辑 → 运行 `sync_skills.py` |
| `skills/*/references/` | 按需加载的详细资料 | 手动编辑 → 自动同步 |
| `skills/*/scripts/` | 可执行辅助脚本 | 手动编辑 → 自动同步 |
| `.claude/skills/` | Claude 使用的副本 | 自动同步 |
| `.agents/skills/` | Codex 使用的副本 | 自动同步 |
| `scripts/sync_skills.py` | 同步脚本 | 维护和更新 |
| `.claude/CLAUDE.md` | Claude 配置入口 | 转引全局规则 |
| `.agents/CLAUDE.md` | Codex 配置入口 | 转引全局规则 |

**核心原则**：编辑源 → 同步 → 提交三处副本和索引；`SKILL.md` 保持精简，细节放 `references/`，可执行逻辑放 `scripts/`。
