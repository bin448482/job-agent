---
id: job-agent-quick-reference
name: Job-Agent 快速参考
description: job-agent 正式 CLI 入口、工作流边界与源码只读参考。
tags:
  - cli
  - reference
  - workflow
supports:
  - claude
  - codex
metadata:
  opencode/autoinvoke: true
---

# Job-Agent 快速参考

面向已入门/维护者做正式命令速查与边界核对。零背景新用户先走 `job-agent-onboarding` 完整引导（先 `python -m cli doctor check` 体检、按后果选动作、失败看映射），不要直接从本页跳进 workflow 命令。回答零背景用户时先明确建议走 `job-agent-onboarding` 完整引导（可同时把只读 `doctor check` 作为引导第一步给出）；失败按 onboarding 体检映射一次修一项并重跑只读检查；多设备先确认目标设备序列号。

白话导航（新用户第一步到下一步）：

1. 先只读 `python -m cli doctor check` 看环境是否就绪（默认多行文本，退出码 0 没要修、1 运行/设备问题、2 配置问题；`SKIP` 是前置没满足没查、不代表通过）。
2. 无画像先转 `resume-interview` 初始化并确认资料，回来复检再选动作；细节走 onboarding 的体检映射与设备分支表。
3. 手机没连好先按 `adb devices -l` 分支在手机上处理（开 USB 调试、点允许、重连、确认目标序列号），再重跑只读体检。
4. 五选一动作的前置与后果、unknown 正向处理和汇报模板以 `job-agent-onboarding` 为准，本页只给正式 CLI 合同速查。

以当前正式 CLI、根目录及模块 `AGENTS.md` 为合同。本 skill 汇总常用入口；画像初始化与资料深流程转到 `resume-interview`，市场样本分析与差距报告深流程转到 `job-supervisor`。

## 正式 CLI

从 job-agent 仓库根目录运行。以下列出正式命令组；各参数细节可用对应 `--help` 查看，帮助命令不读取 `.env`。

```text
python -m cli doctor {status|adb|database|workflow|check|fix} [--format text|json] [--workflow unread-messages] [--profile PATH] [--probe-llm|--no-probe-llm]
python -m cli workflow new-jobs --serial SERIAL [--manual] [--evidence-dir DIR] [--profile PATH] [--max-seconds N]
python -m cli workflow unread-messages --serial SERIAL [--db PATH] [--profile PATH] [--max-conversations N] [--max-seconds N] [--no-authorize-replies|--authorize-replies] [--no-authorize-resume|--authorize-resume] [--no-authorize-wechat|--authorize-wechat] [--no-authorize-phone|--authorize-phone] [--no-authorize-delete-rejected|--authorize-delete-rejected]
python -m cli workflow unread-reply --serial SERIAL --conversation KEY_OR_ITEM [--db PATH] [--profile PATH] [--max-seconds N] [--no-authorize-replies|--authorize-replies] [--no-authorize-resume|--authorize-resume] [--no-authorize-wechat|--authorize-wechat] [--no-authorize-phone|--authorize-phone] [--no-authorize-delete-rejected|--authorize-delete-rejected]
python -m cli workflow chat-shortcut --serial SERIAL --action {resume|confirm-resume|wechat|confirm-wechat|phone|confirm-phone|cancel} [--expect-conversation KEY] [--max-seconds N]
python -m cli workflow cleanup --serial SERIAL (--dry-run|--delete) [--max-seconds N]
python -m cli inbox {list|show|dismiss|verify|reply|reconcile|supplement} ...
python -m cli profile {init|import|apply|render|pending|extract} ...
python -m cli market {analyze|html-verify} ...
python -m cli auto {plan|run} ...
python -m cli query jobs [--db PATH] [--pending] [--limit N] [--platform PLATFORM] [--format text|json]
```

命令通常向 stdout 输出单行 JSON；`inbox list/show`、`query jobs`、`auto plan` 等可选 text 格式。`inbox show` 是唯一向 stdout 展示聊天正文的入口。

同一项目目录只供一个人使用，不支持多个人共用同一项目目录；多人共用一台开发机时必须各自使用独立的项目目录/独立 checkout 和各自的 `.env`、数据库、画像、日志与 `data/`。`--profile`/`--db` 只是同一使用者管理多份画像/数据库的局部选项，只覆盖部分命令，不能完整隔离多人：当前 `.env` 只有一份，`new-jobs` 拒绝 `--db`，`inbox`/`cleanup`/`auto run` 等不能完整按用户切换数据，默认画像、日志和 `data/` 派生目录仍共享。

### Doctor 与新职位

`doctor check` 是只读环境检查，普通 check 包含未读共享预检项（仅报告，不等于发送探针）但默认不发送模型探针。指定 `--workflow unread-messages` 时默认发送一次固定合成探针；`--no-probe-llm` 关闭。未指定 workflow 时只有显式 `--probe-llm` 才探测。`doctor fix` 只做支持的本地修复且拒绝开启探针（不支持 `--probe-llm`）；`fix --workflow unread-messages` 仅补缺失模板和目录，不覆盖已有文件。

`new-jobs` 不要求 LLM 配置（无需 LLM，也不校验 LLM 配置）；本机画像的 `new_job_greeting` 可覆盖默认招呼句，画像缺失或非法时用通用默认句。`--manual` 只跳过冷却，自然日日限仍生效。`--evidence-dir` 默认关闭，只保存 B1 `open_job` 同一次点击前后的本机证据，应放在 Git 忽略目录（如 `data/acceptance`）。

### 未读工作流

打开未读会话会消耗未读状态。`unread-messages` 与目标会话 `unread-reply` 的 replies、resume、wechat、phone、delete-rejected 五类动作默认都授权执行；对应 `--no-authorize-*` 关闭单项，显式 `--authorize-*` 可开启。授权来源在审计中区分 `user_explicit`、`policy_default`、`none`。二者先做共享配置/画像/提示词/隐私预检与合成探针，再打开既有数据库和设备。

`unread-messages --db PATH` 指定既有且 schema 完整的库；`--max-conversations N` 必须为正整数。`--max-seconds 0` 表示没有整批总时限，负数非法。`unread-reply --conversation KEY_OR_ITEM` 必须指定目标，只处理该会话，不扫描未读列表，也不补读完整历史；当前视口无 HR 入站时会有界上滑到最近入站视口。回复至多发送一次；顶部动作按授权执行，输出状态包括 `sent`、`no_reply`、`not_found`、`blocked`、`unknown`。

### 顶部动作与清理

`chat-shortcut` 是独立入口（当前聊天单次入口），不读数据库、不调用 LLM，也不并入未读批次。七个 action 为 `resume`、`confirm-resume`、`wechat`、`confirm-wechat`、`phone`、`confirm-phone`、`cancel`；`--expect-conversation` 只能与 `cancel` 一起用（仅用于 `cancel`）。

`cleanup` 必须在 `--dry-run` 与 `--delete` 中显式二选一，缺省为 `mode_required`，同时提供为 `dry_run_delete_conflict`。其他工作流不支持这两个选项，返回 `dry_run_unsupported` 或 `delete_unsupported`。`--dry-run` 只读扫描，不写库；默认保留期为严格超过 7 天，未读未知或未读会话不进入候选。`--delete` 打开既有库，按当前代码的严格超期 HR 与可确认身份筛选，未读标志本身不阻止候选，并先审计再删除。删除结果 `unknown` 或 `not_performed` 会停止批次，不重试。

### Inbox、画像、市场、调度与查询

- `inbox list/show/dismiss/supplement` 是本地命令；list 不含正文，show 展示指定正文并是 stdout 正文唯一例外。`dismiss` 必须且只能给 `ITEM` 或 `--followup-id N`，关闭具体待办并留审计。`inbox list --needs-review` 同时列出持久未读审核项（`item_id` 形如 `review:<id>`，脱敏、不含正文或身份明文），`inbox show review:<id>` 可查看，`inbox dismiss review:<id> --note ...` 在用户确认后幂等关闭并保留审计。`supplement` 导出本地缺失事实问题或回写已确认答案，不发送消息、不关闭 pending。`verify/reply/reconcile` 是设备命令；默认总预算 90 秒。`inbox reply` 发送人工回复并保留聊天/发送记录，本身不写 profile；`reconcile` 只处理 `unread_resume` unknown，执行只读核对并收敛记录。
- `profile init/import/apply/render/pending/extract` 不操作设备，用于本地画像维护（不是纯本地：只有 `extract` 会调用受限 LLM 生成待确认候选，不直接写入/更新画像）；`extract` 仅从人工已核验的 `inbox reply` 发送记录抽取待确认候选，不自动写画像；`apply` 必须显式 `--confirm-ids`（或用户明确全选时的 `--confirm-all`）确认后才写入 `answerable` 事实，未确认内容保持 `needs_human`。画像初始化、资料核实与简历深流程转到 `resume-interview`。
- 交互后 profile 更新闭环：以下任一交互只要带出可能沉淀的新个人事实/答案，agent/bot 必须主动用白话、脱敏询问是否把这部分内容整理进 profile 供下次自动回复引用（一次只问与本次新增事实相关的问题，不粘贴真实画像/聊天正文/凭据）：`inbox reply` 人工回复 HR 成功后（无论自动审核是否触发）；`inbox show` 的 `missing_fact_keys`、`profile pending` 或 HR 新消息提出个人问题时用户给出答案/补充（必要时 `inbox supplement` 导出问题并确认回写）；`auto run` 返回 `needs_user`/`review_required`/`unknown_quarantine`/`device_disconnected` 或 Inbox 有 `review:<id>` 待审核项时，用户的解释、纠正或决定中带出的新事实/偏好/关键信息；处理 Inbox 待办/审核项（`inbox dismiss --note`、`inbox verify`、`inbox reply`、`inbox reconcile` 等）时用户说明的原因、补充的答案或纠正的事实；普通对话中用户主动提供或更正个人事实、经历、技能、期望、可面试时段等（如 `years_experience`、`salary_expectation`、`interview_availability` 或其他可答事实）。`inbox reply` 本身不写 profile；用户同意时先运行 `python -m cli profile extract --db PATH --profile PATH` 生成待确认候选快照（或 `inbox supplement` 导出缺失事实问题）并完整回显，用户明确确认哪些事实可用于回答后才运行 `python -m cli profile apply --candidates <候选> --confirm-ids <ids> --profile PATH` 写入 `answerable`；不自动 apply、不把抽取结果当已确认事实、不从未读模型草稿生成候选（未读模型草稿不是事实来源）。用户拒绝时 profile 保持不变，仅保留本次聊天/发送记录，不把未确认内容写成 `answerable`，也不在后续同一未变内容上反复追问或自动写入。该询问只是事实沉淀确认，不是启动审批，不阻止或拖延用户已下达真实命令。
- `market analyze` 分析既有岗位样本，产出报告；`market html-verify` 校验外部 agent 页面。市场分析的详细流程转到 `job-supervisor`。
- `auto plan` 只读计算建议；优先级为 unread > new-jobs > cleanup（未读 > 新职位 > 清理）。`auto run` 启动 supervisor 并调用已有工作流，具有真实设备/业务副作用；unknown 会隔离该动作并切只读。未读没有整批总时效，具体预算规则以 CLI 和模块索引为准。自动运行和未读自动回复都不会自动写入 profile；新事实仍走交互后的主动询问、候选回显与用户确认流程。
- `auto run` 的非静默停机：未读非完成结果分为 A（系统/执行问题，同轮有界重试，耗尽后转 `needs_user`）、B（意图/人工判断，不重试，进 Inbox 待审核）、C（需用户确认，不重试）、unknown（隔离只读待核对）与 device（设备断开）。单行 JSON 与 journal 输出 `needs_user`（`required`、`category`、`kind`、`reason`、`options`、`review_ids`、`review_count`）、`review_required`、`stopped_reason`、`pending_reviews`，halted 退出码 1；**不阻塞 stdin/TTY 提问**。`needs_user` 或 `inbox list --needs-review` 有 `review:<id>` 项时，agent/bot 必须先用白话向用户说明原因和选项、等待用户明确选择，再按选择调用 `inbox dismiss review:<id> --note ...`/`doctor check`/`inbox verify`/`inbox reconcile` 并重跑 `auto run`；不得静默停止、不得替用户自动批准，也不得在审核项未处理时继续 `cleanup --delete`/`new_jobs`。
- `query jobs` 只读查询既有库，不创建或初始化数据库；参数有 `--db`、`--limit`、`--platform`；`--pending` 虽在 CLI 参数中暴露，但当前 handler 没有应用它，历史 pending 会话查询已下线。

## 实机验证边界

任何真实设备工作流都从仓库根目录的正式 CLI 启动。新用户路径：先按开头白话导航做只读 `doctor check` 与设备确认，再运行对应的正式 workflow CLI（如 `python -m cli workflow unread-messages`）；用户面不要把内部协作步骤放进新用户操作顺序。内部正式实机验收另行按维护流程先通知协调端（实机操作前先通知协调端，用户确认设备可用不能替代这项通知），再 doctor、再正式 workflow CLI。记录逐项写明入口、是否实际运行、结果和验收状态；未运行就写“未运行、未验收”，不得把计划命令写成已执行。沟通、发送或删除结果 `unknown` 时保留现场和审计状态，不重放、不自动重试，也不要再次点击确认；可只读核对实际状态，适用时用 `inbox reconcile`。离线/mock 检查不能证明实机通过。工作流离线检查放在本机忽略目录，不提交可执行验收脚本；不得把内部 workflow/device/BossActions/数据库写入 API 当作实机入口。

首次使用无画像时：①先在仓库根目录运行 `doctor check`；②转 `resume-interview` skill 初始化画像并确认资料（不要根据示例编造个人资料）；③再回到正式 workflow CLI。已有画像也不能跳过首次环境检查。

## 按需源码参考

- [doctor 命令、探针与修复](references/doctor.md)
- [BOSS facade 源码合同](references/boss-actions.md)
- [数据库结构与只读查询](references/database.md)
- [模块分层与验证约定](references/development-conventions.md)
