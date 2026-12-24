# job-agent-onboarding/ 目录索引

本目录保存面向零背景新用户的首次使用与手机连接后引导 skill，只包含文档，不包含运行代码、真实个人资料或本机数据。

- `SKILL.md`：新用户引导入口。用白话说明 job-agent 是什么（本机 Python CLI + ADB 操作安卓手机 BOSS，业务数据在本机 SQLite 的 `data/` 忽略目录）、能做什么与未实机验收边界；纯问候/无背景表达同样进入完整引导，未提手机先体检再分流；环境未备先停（Python 3.13/.venv/Platform-Tools/.env.example 与报错先停）；首次接触按“白话说明 → 只读 `python -m cli doctor check`（默认多行、退出码与状态含义、体检失败映射）与状态概括 → 带前置与真实后果的选项”的顺序，不先抛 workflow 术语；`adb devices -l` 无输出/unauthorized/offline/多设备分支与 SERIAL 来源（不编造）；解释 SERIAL、workflow、unknown/待办 Inbox、画像、副作用、检查点、probe/preflight/schema/trace/IME 与结果码；覆盖 unread-messages 打开会话消耗未读标记及五类动作默认全开、new-jobs 默认 5 个职位/固定招呼/每日上限 10/冷却 30 分钟与 `--manual`、cleanup 的 `--dry-run|--delete` 二选一（`mode_required` 只是提示）与先审计后删除、doctor check/auto plan 只读；明确“自动运行”直接执行真实 `python -m cli auto run --serial SERIAL`（不改 dry-run、不追问确认、不要求关闭授权）、不追加确认、不主动劝关授权、手机可随时断开（Ctrl+C/拔线）与断线/unknown 有序正向路径（list→show→verify/reconcile→保留现场）边界；明确交互后（`inbox reply` 人工回复成功、HR 追问/缺失事实、`auto run` 的 `needs_user`/`review_required`/`unknown_quarantine`/`device_disconnected` 与 `review:<id>` 审核项、Inbox 待办处理、普通对话提供或更正个人事实）要主动用白话脱敏询问是否整理进 profile（`inbox reply` 不写 profile、`profile extract` 或 `inbox supplement` 仅生成待确认候选并完整回显、用户明确确认可用于回答后 `profile apply --confirm-ids`、拒绝则 profile 保持不变且不反复追问；一次只问本次新增事实相关问题；询问不是额外启动审批）；包含公开仓库脱敏规则、LLM 数据流披露、不连接外部 connector；首次无画像（及没手机时的本地事项）走 `resume-interview`，完成标志与回 onboarding 复检、`job-supervisor` 补事实回路；执行后 6 行模板汇报结果/证据位置/未测项/unknown 与下一步，并给出“手机连了，帮我执行一下”和“我想你自动运行”两类示例回应。
- `AGENTS.md`：本目录内容索引。
- `CLAUDE.md`：仅通过 `@AGENTS.md` 引用本索引。

内容边界：本 skill 是行为与沟通说明，不是额外授权；不写入真实画像、聊天、截图、日志、凭据或 `data/`；不把离线/合成检查当实机验收。修改源 skill 后在仓库根运行 `python scripts/sync_skills.py sync`，同步 `.claude/skills/job-agent-onboarding/` 与 `.agents/skills/job-agent-onboarding/` 副本并更新三处 `index.json`；三处同名 skill 内容必须一致。目录内容变动时同步维护本索引。

纯合成评测案例位于 `evals/skills/job-agent-onboarding/cases.json`（20 例，含人工回复后主动询问是否更新 profile、同意走候选+确认+`profile apply` 流程、拒绝不更新，以及 HR 追问/缺失事实、auto run needs_user/review 审核项交互、普通对话新事实等交互后询问案例）；离线校验：`python evals/skills/validate_offline.py --skill job-agent-onboarding`。正式模型评测使用 `evals/skills/run_skill_eval.py`，结果仅写入被忽略的项目根目录 `data/evals/skills/`，不得提交模型原始输出；离线与合成检查不代表真实 LLM 或实机验收通过。
