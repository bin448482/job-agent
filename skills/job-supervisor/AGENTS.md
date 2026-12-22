# job-supervisor Skill 目录指南

## 目录职责

提供岗位样本需求与画像差距分析的 agent 工作流说明，不实现 CLI 或修改画像。

## 文件职责

- `SKILL.md`：Skill 入口含快速开始前置清单（已确认画像、样本门槛 0/2–19 不足与 1 条单 JD 与 20+ 市场分析、有效 LLM 配置与数据库路径，不满足给明确去向）、最小可跑 `market analyze` 命令再加筛选、报告阅读方法、建议补事实后经 `resume-interview` 确认再 `--refresh-profile-map` 复跑的回路与边界。
- `references/market-rubric.md`：样本门槛、需求/证据等级、矩阵、优先级和虚构示例。
- `CLAUDE.md`：仅转引本目录指南。

## 同步与限制

源文件位于 `skills/job-supervisor/`；变更后运行 `python scripts/sync_skills.py sync`，并检查 `.claude/skills/`、`.agents/skills/` 及三份 `index.json`。报告只描述已采集样本，不读真实画像或语料做文档示例；Skill 不发送、不操作设备、不写画像。
