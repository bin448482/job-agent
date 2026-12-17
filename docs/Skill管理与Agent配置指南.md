# Skill 管理与 Agent 配置指南

## 架构概览

job-agent 使用统一的 skill 管理：`skills/` 是唯一源目录，`.claude/skills/` 和 `.agents/skills/` 是同步副本。当前索引包含 3 个运行时 skill：`job-agent-quick-reference`、`job-supervisor`、`resume-interview`；三处 `index.json` 应保持一致。

```text
项目根目录
├── skills/                              ← 主 skill 源库
│   ├── AGENTS.md
│   ├── index.json
│   ├── job-agent-quick-reference/
│   │   └── SKILL.md
│   ├── job-supervisor/
│   │   └── SKILL.md
│   └── resume-interview/
│       └── SKILL.md
│
├── .claude/                             ← Claude agent 配置
│   ├── CLAUDE.md                        @/AGENTS.md
│   └── skills/
│       ├── AGENTS.md
│       ├── index.json
│       ├── job-agent-quick-reference/
│       │   └── SKILL.md
│       ├── job-supervisor/
│       │   └── SKILL.md
│       └── resume-interview/
│           └── SKILL.md
│
├── .agents/                             ← Codex agent 配置
│   ├── AGENTS.md
│   ├── CLAUDE.md                        @/AGENTS.md
│   └── skills/
│       ├── AGENTS.md
│       ├── index.json
│       ├── job-agent-quick-reference/
│       │   └── SKILL.md
│       ├── job-supervisor/
│       │   └── SKILL.md
│       └── resume-interview/
│           └── SKILL.md
│
├── scripts/
│   └── sync_skills.py                   ← 同步脚本
│
├── AGENTS.md                            ← 全局规则
└── CLAUDE.md                            ← 转引 @AGENTS.md
```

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

Claude 从 `.claude/skills/<skill-id>/SKILL.md` 读取运行时 skill；例如快速参考位于 `.claude/skills/job-agent-quick-reference/SKILL.md`，Job Supervisor 与简历访谈分别位于同名目录。

### Codex

```text
使用 job-agent-quick-reference skill 查询 B2 发送消息的依赖
```

Codex 从 `.agents/skills/<skill-id>/SKILL.md` 读取与 Claude 同源的内容；例如快速参考、Job Supervisor、简历访谈分别使用三个同名入口。

## Skill 同步工作流

### 新增 Skill

1. 创建源目录和文件：

   ```text
   skills/my-new-skill/SKILL.md
   ```

2. 在 `SKILL.md` 顶部添加 YAML 前言：

   ```yaml
   ---
   id: my-new-skill
   name: 我的新 Skill
   description: 用途说明
   tags:
     - tag1
     - tag2
   supports:
     - claude
     - codex
   ---

   # 正文...
   ```

3. 运行同步：

   ```bash
   python scripts/sync_skills.py sync
   ```

4. 自动生成：

   - `.claude/skills/my-new-skill/SKILL.md`
   - `.agents/skills/my-new-skill/SKILL.md`
   - `skills/index.json`
   - `.claude/skills/index.json`
   - `.agents/skills/index.json`

5. 提交源目录、两个副本目录和三处 `index.json`。

### 修改现有 Skill

1. 编辑源文件：

   ```text
   skills/job-agent-quick-reference/SKILL.md
   ```

2. 运行同步：

   ```bash
   python scripts/sync_skills.py sync
   ```

3. 检查三处 `SKILL.md` 内容和 `index.json` 一致后提交。

### Skill 检查清单

- [ ] 源文件路径是 `skills/{id}/SKILL.md`
- [ ] 包含 YAML 前言（`id`、`name`、`description`、`supports`）
- [ ] `supports` 包含 `claude` 和 `codex`（或按需指定）
- [ ] 内容清晰、包含示例
- [ ] 已运行 `python scripts/sync_skills.py sync`
- [ ] 提交源目录、两个副本目录和三处 `index.json`

## 命令参考

```bash
# 同步所有 skill
python scripts/sync_skills.py sync

# 列出所有 skill
python scripts/sync_skills.py list

# 仅同步到 Claude
python scripts/sync_skills.py sync-claude <skill-id>

# 仅同步到 Codex
python scripts/sync_skills.py sync-codex <skill-id>
```

## 目录说明

### `skills/` — 主 Skill 源库

- 职责：存放所有 skill 源定义，是唯一真相来源。
- 文件：`<name>/SKILL.md`、`index.json`、`AGENTS.md`。
- 维护：新增、修改、删除都在这里进行；不要直接编辑副本。

### `.claude/skills/` — Claude 使用的副本

- 从 `skills/` 同步。
- 包含 `AGENTS.md`、`index.json` 和每个 skill 的 `SKILL.md`。
- 下次同步会覆盖同名 skill 目录。

### `.agents/skills/` — Codex 使用的副本

- 从 `skills/` 同步。
- 结构与 `.claude/skills/` 一致。

### `scripts/sync_skills.py`

- 负责复制目录形式 skill、维护三处 `index.json`。
- 同时兼容旧的平面 `*.md` skill，但新 skill 统一使用 `<name>/SKILL.md`。

## 常见问题

### Q: Codex 怎样访问 skill？

A: Codex 从 `.agents/skills/<skill-id>/SKILL.md` 读取；该目录由 `python scripts/sync_skills.py sync` 从 `skills/` 整目录同步。

### Q: 修改 skill 后需要重新同步吗？

A: 需要。修改 `skills/<name>/SKILL.md` 后运行同步，否则两个 agent 目录仍是旧副本。

### Q: 能否为 Claude 和 Codex 创建不同的 skill？

A: 可以。在 YAML 前言中设置 `supports: [claude]` 或 `supports: [codex]`。

### Q: 能否手动编辑 `.claude/skills/` 或 `.agents/skills/`？

A: 不建议。它们是自动生成的副本，下次同步会覆盖；应编辑 `skills/` 中的源文件。

### Q: `index.json` 是做什么的？

A: 记录该目录下有哪些 skill，便于工具和脚本查询；由同步脚本生成。

### Q: 删除 skill 后怎样清理？

A: 删除 `skills/<name>/`，同时删除 `.claude/skills/<name>/` 和 `.agents/skills/<name>/`，再运行同步更新 `index.json`。

### Q: 旧的平面文件 `skills/<name>.md` 还能用吗？

A: 同步脚本仍兼容，但当前标准是目录形式 `<name>/SKILL.md`；新增 skill 不再使用平面文件。

## 总结

| 位置 | 用途 | 维护方式 |
|---|---|---|
| `skills/` | 主 skill 源库 | 手动编辑 → 运行 `sync_skills.py` |
| `.claude/skills/` | Claude 使用的副本 | 自动同步 |
| `.agents/skills/` | Codex 使用的副本 | 自动同步 |
| `scripts/sync_skills.py` | 同步脚本 | 维护和更新 |
| `.claude/CLAUDE.md` | Claude 配置入口 | 转引全局规则 |
| `.agents/CLAUDE.md` | Codex 配置入口 | 转引全局规则 |

**核心原则**：编辑 `skills/<skill-id>/` 源目录 → 运行同步 → 核对 `.claude/skills/`、`.agents/skills/` 两份运行时副本和三处索引。脚本会复制整个 skill 目录（含 `SKILL.md`、`AGENTS.md`、`CLAUDE.md` 与 references），不是只复制正文。
