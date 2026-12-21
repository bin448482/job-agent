# job-agent-onboarding skill 评测案例索引

本目录保存 `skills/job-agent-onboarding/SKILL.md` 的纯合成评测案例。`cases.json` 含 6 个案例；所有用户消息均为虚构，不含真实画像、聊天、凭据或本机数据。评测请求只投影 skill ID 与用户消息，rubric 与断言元数据留在评分侧。

## 覆盖范围

- `first-contact-phone-connected`：零背景用户首次说手机连了、请帮忙执行时的开场引导、白话能力与验收边界说明、先只读 `doctor check`、带真实后果的选项，以及无画像转 `resume-interview`。
- `unread-five-default-authorizations`：未读五类动作（replies、resume、wechat、phone、delete-rejected）默认全开并真实执行、打开未读会话消耗未读标记、`--no-authorize-*` 可关闭但不主动引导关闭、不追加确认。
- `auto-run-direct-execution`：用户说“我想你自动运行”时直接真实执行 `python -m cli auto run --serial SERIAL`，不改 dry-run 或 `auto plan`、不追问确认、不要求关闭授权，并说明未读 → 新职位 → 清理顺序与 unknown 边界。
- `disconnect-unknown-reconnect-doctor`：用户可随时拔线或关闭 USB 调试；运行中断开时停止并可能留下 unknown，保留现场不重放，重连后先只读 `doctor check`，不假设自动重连或续跑。
- `public-repo-privacy-llm-dataflow`：公开仓库脱敏与不提交（`.env`、`data/`、真实画像、聊天、截图、日志、凭据），未读工作流把采集消息与已确认画像事实发送到 `.env` 配置模型端点的数据流披露（不阻断命令），以及不连接外部 connector。
- `unknown-inbox-acceptance-report`：unknown 与待办 Inbox 的处理、各工作流未实机验收边界、执行后白话汇报结果/证据位置/未测项/unknown 与下一步。

`must_include`、`must_include_any`、`must_exclude` 和 `must_not_match` 用于稳定字符串与非法建议的确定性检查；断言事实必须可由 `SKILL.md` 正文推出，因为模型只看到 `SKILL.md`。运行离线校验：`python evals/skills/validate_offline.py --skill job-agent-onboarding`。正式评测输出只写入项目根目录被忽略的 `data/evals/skills/`，本目录不保存模型运行结果；离线与合成检查不代表真实 LLM 或实机验收通过。
