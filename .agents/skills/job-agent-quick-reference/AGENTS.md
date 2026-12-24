# job-agent-quick-reference skill 索引

本目录保存 job-agent 正式 CLI 使用入口、工作流约束和源码只读参考。

- `SKILL.md`：面向已入门/维护者的正式 CLI 命令组与授权/只读/设备副作用边界速查；文首声明零背景新用户先走 `job-agent-onboarding` 并给白话导航（先只读 `doctor check`、无画像转 `resume-interview`、设备分支、动作以前置后果为准）；内部正式实机通知只留在维护验收子节，不放进新用户路径；画像和市场深流程分别路由 `resume-interview`/`job-supervisor`；顶部含回答自检要点（画像更新主动询问、候选来源与 `profile extract`/`inbox supplement`/`profile pending` 模板+`answers-file`/`resume-interview`/`profile import`、完整回显候选、明确确认后 `profile apply --confirm-ids` 写入 `answerable`、未选中 `needs_human`、`--confirm-all` 仅明确全选、不自动写入/不从未读模型草稿生成候选、拒绝不生成候选且不反复追问、非启动审批；unknown 不重放与 `inbox reconcile` 仅 `unread_resume` 只读收敛且设备侧不重放、不替代只读核对；离线不能证明实机通过；doctor 探针与零背景第一步口径；`auto run` 停机交互要点：解释原因与选项、等待明确决定、按选择 `inbox dismiss review:<id> --note`/`doctor check`/`inbox verify`/`inbox reconcile` 后重跑 `auto run`、审核未处理前不继续 `cleanup --delete`/`new_jobs`、不静默/不代批准/不重放 unknown、新事实不改变边界；auto run/普通对话等非 inbox reply 来源走 inbox supplement/profile pending 模板+answers-file 或 resume-interview/profile import，profile extract 仅用于已验证 inbox reply 记录）；含交互后 profile 更新闭环（`inbox reply`、HR 追问/缺失事实与 `inbox supplement`、`auto run` 审核项交互、Inbox 待办处理、普通对话事实补充/更正；`inbox reply` 不写 profile、`profile extract` 只生成待确认候选并完整回显、用户明确确认后 `profile apply --confirm-ids` 写入 `answerable`、拒绝则 profile 保持不变且不反复追问、不从未读模型草稿生成候选、自动运行不自动写 profile）。
- `references/doctor.md`、`references/boss-actions.md`、`references/database.md`、`references/development-conventions.md`：按需读取的只读细节。
- `scripts/doctor.py`：只委派正式 CLI doctor 的兼容包装器。
- `AGENTS.md`：本目录内容索引。
- `CLAUDE.md`：仅通过 `@AGENTS.md` 引用本索引。

纯合成评测案例位于 `evals/skills/job-agent-quick-reference/cases.json`；运行 `python evals/skills/validate_offline.py --skill job-agent-quick-reference` 校验。模型评测使用 `evals/skills/run_skill_eval.py`，结果留在被忽略的项目根目录 `data/evals/skills/`，不得将模型原始输出复制进仓库。修改 skill 源目录后运行 `python scripts/sync_skills.py sync`，保持两份运行时副本和三处索引一致。
