# .agents/ 目录指南

Codex agent 的项目配置目录。

## 目录结构

- `CLAUDE.md`：转引项目规则（`@/AGENTS.md`）；skill 由 `.agents/skills/` 运行时加载。
- `skills/`：Codex 可用的 skill 文件（从主 skills/ 同步）。

## 使用方式

Codex agent 在该项目工作时，会自动加载：
- 根目录的 `AGENTS.md` 和 `CLAUDE.md`（项目全局规则）
- 本目录的 `.agents/CLAUDE.md`（agent 特定配置）
- `skills/` 中的所有 skill（通过脚本 `scripts/sync_skills.py` 同步）

## 同步规则

运行以下命令将 skills 从主目录同步到本目录：
```
python scripts/sync_skills.py sync
```

Codex 在工作时会优先使用本目录的 skill，确保所有 agent 配置保持一致。
