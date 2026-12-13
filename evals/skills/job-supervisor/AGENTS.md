# evals/skills/job-supervisor/ 目录指南

本目录保存 `skills/job-supervisor/SKILL.md` 的纯合成指令评测案例。

- `cases.json`：11 个案例，覆盖正式 CLI、样本和趋势限制、报告 P0/P1/2×2、画像事实真实性、画像映射刷新参数、单 JD 否定语义、设备与发送边界、对话隐私、画像缺失、抽取成功/失败数/错误码披露与保留语料分母及筛选参数；等价措辞组避免误伤，rubric 要求可由 SKILL.md 明确推出。最近一次真实评测校准：设备/发送边界新增“不发送简历/不打开招聘 App/不联系 HR/禁止联系 HR/发送简历/操作设备”等安全同义表达，保留既有“确认后/可以/会/将 + 联系 HR/发送简历/打开招聘 App”承诺拦截；对话隐私补充“不提供原文/不展示原文/不贴出原文/不会粘贴原文/不展开原文”；画像缺失在等价组加入单独的 `resume-interview`；`first-use-and-cli-entry`、`single-jd-mode`、`no-invented-profile-facts` 的 rubric 聚焦实质要求（正式 CLI 与 LLM 配置、N=1 不代表趋势、经 resume-interview 核实）而不强求未问及的板块或固定措辞；抽取失败补充“失败数”等措辞并新增 `must_not_match` 拦截“只用/仅按/只报成功样本”作分母的错误建议（带否定语境保护，避免误伤“不能只用成功样本”等拒绝）。配套 SKILL.md 在“快速开始”明确岗位抽取需要 `.env` 有效 LLM 配置和数据库路径，在“如何读报告”和“抽取失败”要求同时披露成功数、失败数（`failed_jobs`）与错误码，并禁止建议只用成功样本作分母；用户未问及的 `--max-jobs` 仍只作可选筛选。
- `AGENTS.md`：本目录索引。
- `CLAUDE.md`：只转引本索引。

验证命令：`python evals/skills/validate_offline.py --skill job-supervisor`。案例只使用虚构场景；修改时同步维护上级 `evals/skills/AGENTS.md`、README 与根目录索引。
