# Skill 管理与 Agent 配置指南

## 架构概览

job-agent 项目使用统一的 skill 管理系统，支持 Claude 和 Codex 两个 agent 访问同一套 skill 库。

```
项目根目录
├── skills/                        ← 主 skill 源库
│   ├── job-agent-quick-reference.md
│   ├── AGENTS.md
│   └── index.json
│
├── .claude/                       ← Claude agent 配置
│   ├── CLAUDE.md                 (转引 @/AGENTS.md 和 @skills/)
│   ├── skills/                   (从 skills/ 同步)
│   │   ├── job-agent-quick-reference.md
│   │   ├── AGENTS.md
│   │   └── index.json
│   └── opencode.json(c)          (可选：Claude 专属 opencode 配置)
│
├── .agents/                       ← Codex agent 配置
│   ├── CLAUDE.md                 (转引 @/AGENTS.md 和 @skills/)
│   ├── AGENTS.md
│   ├── skills/                   (从 skills/ 同步)
│   │   ├── job-agent-quick-reference.md
│   │   ├── AGENTS.md
│   │   └── index.json
│   └── opencode.json(c)          (可选：Codex 专属 opencode 配置)
│
├── scripts/
│   └── sync_skills.py            ← 同步脚本
│
├── AGENTS.md                      ← 全局规则
├── CLAUDE.md                      ← 转引全局规则
└── ...其他项目文件
```

---

## 配置加载顺序

### Claude Agent

1. **全局规则**：`D:\0-development\works\job-agent\AGENTS.md`
2. **Claude 转引**：`D:\0-development\works\job-agent\CLAUDE.md` → `@/AGENTS.md` + `@skills/`
3. **Claude 配置**：`.claude/CLAUDE.md` → `@/AGENTS.md` + `@skills/`
4. **Claude Skill**：`.claude/skills/*.md`

**结果**：Claude 在该项目工作时，会自动加载全局规则 + 所有 skill

### Codex Agent

1. **全局规则**：`D:\0-development\works\job-agent\AGENTS.md`
2. **Codex 转引**：`.agents/CLAUDE.md` → `@/AGENTS.md` + `@skills/`
3. **Codex 配置**：`.agents/AGENTS.md`
4. **Codex Skill**：`.agents/skills/*.md`

**结果**：Codex 在该项目工作时，会自动加载全局规则 + 所有 skill

---

## 使用方式

### Claude 在项目中工作

```bash
# Claude 自动获得
1. 项目全局规则（AGENTS.md）
2. 所有 skill（skills/*.md）
3. 快速参考（job-agent-quick-reference）
```

在对话中可以直接使用：
```
我想了解 B1 职位读取的所有方法
我需要查询 HRConversation 的字段说明
```

### Codex 在项目中工作

Codex 通过 Orca orchestration 派发时，会自动加载：
```bash
# Codex 自动获得
1. 项目全局规则（AGENTS.md）
2. 所有 skill（.agents/skills/*.md）
3. 快速参考（job-agent-quick-reference）
```

在 Codex 工作时使用 skill：
```
使用 job-agent-quick-reference skill 查询 B2 发送消息的依赖
```

---

## Skill 同步工作流

### 新增 Skill 时

1. **在 `skills/` 中创建源文件**
   ```bash
   # 文件：skills/my-new-skill.md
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

2. **运行同步脚本**
   ```bash
   python scripts/sync_skills.py sync
   ```

3. **自动生成**
   - `.claude/skills/my-new-skill.md`
   - `.agents/skills/my-new-skill.md`
   - `skills/index.json`
   - `.claude/skills/index.json`
   - `.agents/skills/index.json`

4. **提交变更**
   ```bash
   git add skills/ .claude/skills/ .agents/skills/ scripts/
   git commit -m "feat: add my-new-skill"
   ```

### 修改现有 Skill 时

1. **编辑源文件**
   ```bash
   # 修改：skills/job-agent-quick-reference.md
   ```

2. **运行同步**
   ```bash
   python scripts/sync_skills.py sync
   ```

3. **自动更新所有副本和 index.json**

### Skill 检查清单

- [ ] 文件名：`{id}.md`
- [ ] 包含 YAML 前言（id、name、description、supports）
- [ ] `supports` 包含 `claude` 和 `codex`
- [ ] 内容清晰、包含示例
- [ ] 运行 `python scripts/sync_skills.py sync` 同步
- [ ] Git 提交时包含源文件 + 副本 + index.json

---

## 命令参考

### Skill 管理脚本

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

---

## 目录结构详细说明

### `skills/` — 主 Skill 源库

**职责**：
- 存放所有 skill 的源定义
- 单一真相来源（Single Source of Truth）
- 不直接被 agent 使用，仅作为同步源

**文件**：
- `*.md` — Skill 文件（YAML 前言 + Markdown）
- `index.json` — Skill 索引（自动生成）
- `AGENTS.md` — 目录说明

**维护规则**：
- 新增 skill 时在此创建
- 修改时直接编辑
- 删除时手动清理副本

### `.claude/` — Claude Agent 配置

**职责**：
- Claude 的项目配置入口
- 加载全局规则 + skill

**文件**：
- `CLAUDE.md` — 转引 `@/AGENTS.md` 和 `@skills/`
- `skills/` — Claude 使用的 skill（从 skills/ 同步）
- `opencode.json(c)` — 可选：Claude 专属 OpenCode 配置

**使用方式**：
- Claude 进入项目时自动加载此目录
- 若需要 Claude 专属配置，可在 `.claude/opencode.json` 中定义

### `.agents/` — Codex Agent 配置

**职责**：
- Codex 的项目配置入口
- 加载全局规则 + skill

**文件**：
- `CLAUDE.md` — 转引 `@/AGENTS.md` 和 `@skills/`
- `AGENTS.md` — Codex agent 的目录指南
- `skills/` — Codex 使用的 skill（从 skills/ 同步）
- `opencode.json(c)` — 可选：Codex 专属 OpenCode 配置

**使用方式**：
- 通过 Orca orchestration 派发给 Codex 时自动加载
- 若需要 Codex 专属配置，可在 `.agents/opencode.json` 中定义

---

## Skill 加载流程（详细）

### Claude 加载流程

```
Claude 进入项目目录
         ↓
读取项目根 AGENTS.md（全局规则）
         ↓
读取项目根 CLAUDE.md（转引）
  @/AGENTS.md           ← 已读
  @skills/job-agent-quick-reference.md
         ↓
读取 .claude/CLAUDE.md（转引）
  @/AGENTS.md           ← 已读
  @skills/              ← 自动加载 .claude/skills/
         ↓
Claude 可以使用
  - 全局规则（已加载）
  - 所有 skill（已加载）
  - 快速参考（job-agent-quick-reference）
```

### Codex 加载流程

```
Orca 派发 Task 给 Codex
         ↓
Codex 在新 worktree 中启动
         ↓
读取项目根 AGENTS.md（全局规则）
         ↓
读取 .agents/CLAUDE.md（转引）
  @/AGENTS.md           ← 加载全局规则
  @skills/              ← 自动加载 .agents/skills/
         ↓
Codex 可以使用
  - 全局规则（已加载）
  - 所有 skill（已加载）
  - 快速参考（job-agent-quick-reference）
```

---

## 常见问题

### Q: Codex 怎样访问 skill？

A: Codex 通过 `.agents/CLAUDE.md` 和 `.agents/skills/` 访问。运行 `python scripts/sync_skills.py sync` 时会自动同步。

### Q: 修改 skill 后需要重新同步吗？

A: 是的。每次修改 `skills/` 中的 `.md` 文件后，都要运行 `python scripts/sync_skills.py sync` 才能更新副本。

### Q: 能否为 Claude 和 Codex 创建不同的 skill？

A: 可以。在 YAML 前言中设置 `supports: [claude]` 或 `supports: [codex]` 即可。同步脚本会自动对应生成。

### Q: 能否手动编辑 `.claude/skills/` 或 `.agents/skills/` 中的文件？

A: 不建议。这些是自动生成的副本，下次运行同步脚本时会被覆盖。应该编辑 `skills/` 中的源文件。

### Q: `index.json` 是做什么的？

A: 记录该目录下有哪些 skill 及其元数据，便于工具和脚本快速查询。自动生成。

### Q: 如果删除了某个 skill，需要怎样清理？

A: 
1. 从 `skills/` 中删除源文件
2. 手动删除 `.claude/skills/` 和 `.agents/skills/` 中的副本（脚本不追踪删除）
3. 运行 `python scripts/sync_skills.py sync` 更新 `index.json`

---

## 最佳实践

### ✓ 推荐做法

- 所有 skill 都在 `skills/` 中维护源文件
- 定期运行 `sync_skills.py sync` 保持副本最新
- skill 文件使用有意义的 `id` 和 `name`
- YAML 前言包含 `supports` 以明确支持的 agent
- 更新 skill 时同时提交源文件和副本

### ✗ 避免做法

- 在 `.claude/skills/` 或 `.agents/skills/` 中直接编辑文件（会被覆盖）
- 忘记运行同步脚本导致副本过期
- 创建 agent 专属的 skill 而不标注 `supports`
- 删除源文件后不清理副本

---

## 总结

| 位置 | 用途 | 维护方式 |
|-----|------|--------|
| `skills/` | 主 skill 源库 | 手动编辑 → 运行 sync_skills.py |
| `.claude/skills/` | Claude 使用的副本 | 自动同步 |
| `.agents/skills/` | Codex 使用的副本 | 自动同步 |
| `scripts/sync_skills.py` | 同步脚本 | 维护和更新 |
| `.claude/CLAUDE.md` | Claude 配置入口 | 转引规则 + skill |
| `.agents/CLAUDE.md` | Codex 配置入口 | 转引规则 + skill |

**核心原则**：编辑源 → 同步 → 提交
