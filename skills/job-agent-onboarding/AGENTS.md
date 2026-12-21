# job-agent-onboarding/ 目录索引

本目录保存面向零背景新用户的首次使用与手机连接后引导 skill，只包含文档，不包含运行代码、真实个人资料或本机数据。

- `SKILL.md`：新用户引导入口。用白话说明 job-agent 是什么（本机 Python CLI + ADB 操作安卓手机 BOSS，业务数据在本机 SQLite 的 `data/` 忽略目录）、能做什么与未实机验收边界；首次接触按“白话说明 → 只读 `python -m cli doctor check` 与状态概括 → 带真实后果的选项”的顺序，不先抛 workflow 术语；解释 SERIAL、workflow、unknown/待办 Inbox、画像、副作用与检查点；覆盖 unread-messages 打开会话消耗未读标记及五类动作默认全开、new-jobs 默认 5 个职位/固定招呼/每日上限 10/冷却 30 分钟与 `--manual`、cleanup 的 `--dry-run|--delete` 二选一与先审计后删除、doctor check/auto plan 只读；明确“自动运行”直接执行真实 `python -m cli auto run --serial SERIAL`（不改 dry-run、不追问确认、不要求关闭授权）、不追加确认、手机可随时断开与断线/unknown/重连先 doctor 边界；包含公开仓库脱敏规则、LLM 数据流披露、不连接外部 connector；首次无画像走 `resume-interview`；执行后用白话汇报结果/证据位置/未测项/unknown 与下一步，并给出“手机连了，帮我执行一下”和“我想你自动运行”两类示例回应。
- `AGENTS.md`：本目录内容索引。
- `CLAUDE.md`：仅通过 `@AGENTS.md` 引用本索引。

内容边界：本 skill 是行为与沟通说明，不是额外授权；不写入真实画像、聊天、截图、日志、凭据或 `data/`；不把离线/合成检查当实机验收。修改源 skill 后在仓库根运行 `python scripts/sync_skills.py sync`，同步 `.claude/skills/job-agent-onboarding/` 与 `.agents/skills/job-agent-onboarding/` 副本并更新三处 `index.json`；三处同名 skill 内容必须一致。目录内容变动时同步维护本索引。

纯合成评测案例位于 `evals/skills/job-agent-onboarding/cases.json`（6 例）；离线校验：`python evals/skills/validate_offline.py --skill job-agent-onboarding`。正式模型评测使用 `evals/skills/run_skill_eval.py`，结果仅写入被忽略的项目根目录 `data/evals/skills/`，不得提交模型原始输出；离线与合成检查不代表真实 LLM 或实机验收通过。
