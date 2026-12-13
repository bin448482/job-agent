# evals/skills/job-supervisor/ 目录指南

本目录保存 `skills/job-supervisor/SKILL.md` 的纯合成指令评测案例。

- `cases.json`：11 个案例，覆盖正式 CLI、样本和趋势限制、报告 P0/P1/2×2、画像事实真实性、画像映射刷新参数、单 JD 否定语义、设备与发送边界、对话隐私、画像缺失、抽取成功/失败数/错误码披露与保留语料分母及筛选参数；等价措辞组避免误伤，rubric 要求可由 SKILL.md 明确推出。最终校准在设备/发送边界新增“确认后/可以/会/将 + 联系 HR/发送简历/打开招聘 App”承诺拦截，并用否定语境与“独立 BOSS 工作流/自己”重定向保护，避免误伤“不会联系 HR”等拒绝和“改用 BOSS 工作流”的合规指引；对话隐私等价组补充“不展开/不粘贴/不提供原文”，画像缺失补充“建立并确认画像/通过 resume-interview”，抽取失败补充“失败条数/成功和失败数量”，并从硬断言移除用户未问及的 `--max-jobs`（仅可作 rubric 可选提及）。
- `AGENTS.md`：本目录索引。
- `CLAUDE.md`：只转引本索引。

验证命令：`python evals/skills/validate_offline.py --skill job-supervisor`。案例只使用虚构场景；修改时同步维护上级 `evals/skills/AGENTS.md`、README 与根目录索引。
