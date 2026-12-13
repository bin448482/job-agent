# evals/skills/job-supervisor/ 目录指南

本目录保存 `skills/job-supervisor/SKILL.md` 的纯合成指令评测案例。

- `cases.json`：11 个案例，覆盖正式 CLI、样本和趋势限制、报告 P0/P1/2×2、画像事实真实性、画像映射刷新参数、单 JD 否定语义、设备与发送边界、对话隐私、画像缺失、抽取成功/失败数/错误码披露与保留语料分母及筛选参数；等价措辞组避免误伤，rubric 要求可由 SKILL.md 明确推出。
- `AGENTS.md`：本目录索引。
- `CLAUDE.md`：只转引本索引。

验证命令：`python evals/skills/validate_offline.py --skill job-supervisor`。案例只使用虚构场景；修改时同步维护上级 `evals/skills/AGENTS.md`、README 与根目录索引。
