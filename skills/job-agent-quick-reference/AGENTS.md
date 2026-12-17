# job-agent-quick-reference skill 索引

本目录保存 job-agent 正式 CLI 使用入口、工作流约束和源码只读参考。

- `SKILL.md`：完整正式 CLI 命令组、授权/只读/设备副作用边界、实机记录要求，以及画像和市场深流程路由。
- `references/doctor.md`、`references/boss-actions.md`、`references/database.md`、`references/development-conventions.md`：按需读取的只读细节。
- `scripts/doctor.py`：只委派正式 CLI doctor 的兼容包装器。
- `AGENTS.md`：本目录内容索引。
- `CLAUDE.md`：仅通过 `@AGENTS.md` 引用本索引。

纯合成评测案例位于 `evals/skills/job-agent-quick-reference/cases.json`；运行 `python evals/skills/validate_offline.py --skill job-agent-quick-reference` 校验。模型评测使用 `evals/skills/run_skill_eval.py`，结果留在被忽略的项目根目录 `data/evals/skills/`，不得将模型原始输出复制进仓库。修改 skill 源目录后运行 `python scripts/sync_skills.py sync`，保持两份运行时副本和三处索引一致。
