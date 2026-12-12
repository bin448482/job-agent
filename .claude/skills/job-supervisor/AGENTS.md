# job-supervisor Skill 目录指南

## 目录职责

提供岗位样本需求与画像差距分析的 agent 工作流说明，不实现 CLI 或修改画像。

## 文件职责

- `SKILL.md`：Skill 入口、CLI 用法、报告阅读方法与边界。
- `references/market-rubric.md`：样本门槛、需求/证据等级、矩阵、优先级和虚构示例。
- `CLAUDE.md`：仅转引本目录指南。

## 同步与限制

源文件位于 `skills/job-supervisor/`；变更后运行 `python scripts/sync_skills.py sync`，并检查 `.claude/skills/`、`.agents/skills/` 及三份 `index.json`。报告只描述已采集样本，不读真实画像或语料做文档示例；Skill 不发送、不操作设备、不写画像。
