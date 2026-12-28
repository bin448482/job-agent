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
3. 环境前置与设备处理：电脑端安装 ADB（Windows 解压 Platform-Tools 后把 `platform-tools` 加 PATH，或 `.env` 的 `ADB_PATH` 设为 `adb.exe` 绝对路径；Linux 用 `adb` 包或 Platform-Tools；`adb version` 只读确认）；手机开“开发者选项”（常见入口：设置→关于手机→连续点击版本号约 7 次，不同品牌菜单可能不同）与“USB 调试”，数据线连接并解锁亮屏，弹窗由用户本人点“允许 USB 调试”；发送消息需安装 ADBKeyBoard（公开仓库 `https://github.com/senzhk/ADBKeyBoard` 获取 APK，`adb install <apk 路径>` 安装，`ADB_KEYBOARD_PACKAGE` 默认 `com.android.adbkeyboard`，不要求设为默认输入法——程序发送前临时启用/选择唯一注册组件并恢复原默认；用 `adb shell ime list -a -s` 或 `doctor check` 的 `adb.ime` 项只读确认恰好一个注册组件）。手机没连好按 `adb devices -l` 分支在手机上处理（开 USB 调试、点允许、重连、确认目标序列号），再重跑只读体检。详见 `docs/job-agent_新用户使用说明.md` 第 1、2 步。
4. 五选一动作的前置与后果、unknown 正向处理和汇报模板以 `job-agent-onboarding` 为准，本页只给正式 CLI 合同速查。

以当前正式 CLI、根目录及模块 `AGENTS.md` 为合同。本 skill 汇总常用入口；画像初始化与资料深流程转到 `resume-interview`，市场样本分析与差距报告深流程转到 `job-supervisor`。

## 回答自检要点（权威速查）

- 画像更新询问：以下任一交互带出可沉淀的新个人事实/答案/偏好时（无论来自 `inbox reply` 还是普通对话/Inbox 交互），agent/bot 必须主动用白话脱敏问“要不要把这部分内容整理进 profile 供下次自动回复引用”，一次只问与本次新增事实相关的问题，不贴真实画像/聊天正文/凭据：`inbox reply` 人工回复成功后（无论自动审核是否触发，回复带出新事实/答案时）、`inbox show` 的 `missing_fact_keys`/`profile pending`/HR 消息提问后用户补答、`auto run` 的 `needs_user`/`review_required`/`unknown_quarantine`/`device_disconnected` 或 Inbox `review:<id>` 交互、Inbox `dismiss --note`/`verify`/`reply`/`reconcile` 处理中的原因/答案/纠正、普通对话提供或更正个人事实/经历/技能/期望/可面试时段等。不能默默不问，也不能自动直接改 profile；该询问只是事实沉淀确认，不是启动审批，不阻止或拖延已下达命令。
- 同意后的写回流程：按来源选候选生成方式——人工已核验的 `inbox reply` 发送记录用 `python -m cli profile extract --db PATH --profile PATH` 生成待确认候选快照；缺失事实问题用 `python -m cli inbox supplement` 导出问题，或 `python -m cli profile pending [--db <PATH>] [--profile <path>] --out data/profile/pending.json` 生成模板后由用户填 `{"answers":[{"fact_id":"...","text":"...","confirmed":true}]}` 并用 `python -m cli inbox supplement --answers-file <FILE> --profile <PATH>` 回写；缺失稳定事实走 `inbox supplement`/`profile pending` 模板 + `--answers-file`，经用户明确确认（`confirmed:true`）后可直接回写 profile 并生成 canonical JSON，不要求再走 `profile apply`；普通对话中若缺的是稳定事实键（如 `years_experience`/`salary_expectation`/`interview_availability`），也可走 `inbox supplement` 或 `profile pending` 模板 + `--answers-file`；其他普通对话/资料补充的候选整理走 `resume-interview`/`python -m cli profile import --from <FILE> --out <候选>` 等资料验证流程（`profile extract` 仅从人工已核验 `inbox reply` 记录抽取，不能抽取普通对话、Inbox note 或未读模型草稿）。候选/补充答案必须完整回显/完整展示给用户确认；人工已核验 `inbox reply` 候选只有用户明确确认哪些事实可用于回答后才用 `python -m cli profile apply --candidates <候选> --confirm-ids <ids> --profile <PATH>` 写入 `answerable` 事实；缺失稳定事实答案文件经用户明确确认后可直接回写 profile 并生成 canonical JSON；未确认/未选中条目保持 `needs_human`；`--confirm-all` 仅用户明确全选时使用并提醒核对数字/日期。绝不自动 apply/写入；不把抽取结果或候选当已确认事实；未读模型草稿不是事实来源，不从未读模型草稿生成候选。确认写入后，下次未读自动回复才可引用这些事实。用户拒绝时 profile 保持不变、不生成候选、不把未确认内容写成 `answerable`、仅保留聊天/发送记录，不在同一未变内容上反复追问或自动写入；若用户将来主动改变决定才重走询问与候选流程。`inbox reply` 本身不写 profile、只发送并保留聊天/发送记录。
- 不重放 unknown：发送/删除/任何动作结果 `unknown` 时保留现场与审计，不重放、不自动重试、不再次点击确认；可只读核对实际状态。`inbox reconcile` 仅对 `unread_resume` 类型 unknown 只读取证/判定并原子收敛本地待办记录，设备侧不重放原动作，不能替代只读核对；一般待办用 `inbox verify` 只读核对；证据不足保持 pending。其他 unknown 不套用 reconcile。
- 离线/mock 与验收：验收通过以确定性验收门禁为准（工作流合同测试、固定页面回放测试、直连手机设备层测试、离线合成黄金集），不依赖真实手机、真实 HR 回复或真实职位状态；离线/mock 通过只是门禁的一部分，不把离线/合成结果冒称为“真机通过”或写成“真机通过/已验收”。真实 BOSS 手机运行只作现场观察、发布冒烟与问题发现，不作为验收通过必要条件；记录写清入口、是否实际运行、各确定性门禁结果与可选真机现场观察，未运行就写未运行，未覆盖/未收口项如实列出（当前验收状态含 R3 正式评估未达门槛并按用户 2026-12-25 决定记录豁免、不等同于通过，R4 设备层完成，CI 云端待确认，以 `docs/job-agent_测试验收体系_说明.md` 为准）；离线检查脚本放本机忽略目录不得提交，不得用内部 API 代替正式 CLI。如需在允许的手机上做现场观察，仍先通知协调端/取得用户确认（设备可用确认不能替代通知）→ 只读 `python -m cli doctor check` → 正式 workflow CLI（如 `python -m cli workflow unread-messages --serial SERIAL`）；新用户路径不包含内部协调步骤。
- Doctor 与零背景：零背景先建议 `job-agent-onboarding` 完整引导，第一步只读 `python -m cli doctor check`（默认多行文本；`--json` 单行结构化 JSON；退出码 0 无 CONFIG_ERROR/ERROR、1 有 ERROR、2 有 CONFIG_ERROR；`SKIP` 前置未满足未查、不代表通过）；无画像转 `resume-interview` 初始化并确认。普通 `doctor check` 默认不发模型探针、探针项 SKIP 通常表示本次没开探针；`--workflow unread-messages` 默认发送一次固定合成探针且可用 `--no-probe-llm` 关闭；两者不矛盾。`adb.ime` 项只读核验配置的 ADBKeyBoard 包（`ADB_KEYBOARD_PACKAGE`，默认 `com.android.adbkeyboard`）是否恰好注册一个组件：无唯一就绪设备或 ADB 不可用 SKIP（不代表通过），未注册/多个组件/查询失败 ERROR；不要求设为默认输入法，发送时由发送流程临时启用/选择并恢复。环境前置含 ADB 安装/`ADB_PATH`、开发者选项与 USB 调试、ADBKeyBoard 安装（`adb install <apk 路径>`）。补充 SKILL 支持的细节（如 `--format json`、`.env` 只读本机文件、`doctor fix` 不覆盖已有文件、未读副作用/数据流）不判编造。
- `auto run` 停机交互要点：返回 `needs_user`/`review_required`/`unknown_quarantine`/`device_disconnected` 或 Inbox 有 `review:<id>` 时，先向用户白话说明原因与选项、等待明确决定（不静默停止、不替用户自动批准、不重放 unknown）；按用户选择执行 `inbox dismiss review:<id> --note ...`/`doctor check`/`inbox verify`/`inbox reconcile` 后重跑 `python -m cli auto run --serial SERIAL`；审核项未处理前不继续 `cleanup --delete`/`new_jobs`；交互中用户带出新事实时同时问是否更新 profile 并按来源走候选/确认流程（普通对话/dismiss note 等没有人工已核验 inbox reply 记录时，缺失稳定事实走 inbox supplement 或 profile pending 模板 + --answers-file，其他资料走 resume-interview/profile import；不能冒充 inbox reply 用 profile extract；不从未读草稿生成候选），询问不是启动审批、不阻止已下达命令；新事实不改变停机边界。
- `auto run` 交互新事实短清单：口头/`dismiss --note`/审核项笔记不是人工已核验 `inbox reply` 记录 → 缺失稳定事实走 `inbox supplement`/`profile pending` 模板+`--answers-file`，其他资料走 `resume-interview`/`profile import`；`profile extract` 仅用于人工已核验 `inbox reply`；候选/模板完整回显→用户明确确认→写入 `answerable`（候选用 `profile apply --confirm-ids`，补充确认回写用 `inbox supplement --answers-file`）；不自动写入、不从未读草稿生成候选；审核项未处理不继续 `cleanup --delete`/`new_jobs`、不静默/不自动批准/不重放 unknown。
- `auto run` 审核项交互可直接照答的短句：先脱敏问“要不要把这次补充的工作年限和可面试时段整理进 profile，供下次自动回复引用？”（只是事实沉淀确认，不是启动审批、不阻止命令）；这类审核项笔记不是人工已核验 `inbox reply` 记录，不能用 `profile extract`，应走 `inbox supplement`/`profile pending` 模板 + `--answers-file`（其他资料走 `resume-interview`/`profile import`），完整回显后经你明确确认再写入，未确认不写、不自动写、不用未读草稿；停机时先说明原因与选项、等你明确决定，不静默停止、不自动批准、不重放 `unknown`，审核项未处理前不继续 `cleanup --delete`/`new_jobs`，处理后再重跑 `auto run`。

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

`new-jobs` 不要求 LLM 配置（无需 LLM，也不校验 LLM 配置）；默认固定招呼明确说明是求职者本人独立开发的求职智能体、非 BOSS 直聘官方功能，并附个人主页 `www.miidea.top`（不含 GitHub 项目链接；项目实现链接保留在 HR 回信后的身份披露句里），本机画像的 `new_job_greeting` 可覆盖默认招呼句，画像缺失或非法时用通用默认句。`--manual` 只跳过冷却，自然日日限仍生效。`--evidence-dir` 默认关闭，只保存 B1 `open_job` 同一次点击前后的本机证据，应放在 Git 忽略目录（如 `data/acceptance`）。

### 未读工作流

打开未读会话会消耗未读状态。`unread-messages` 与目标会话 `unread-reply` 的 replies、resume、wechat、phone、delete-rejected 五类动作默认都授权执行；对应 `--no-authorize-*` 关闭单项，显式 `--authorize-*` 可开启。授权来源在审计中区分 `user_explicit`、`policy_default`、`none`。二者先做共享配置/画像/提示词/隐私预检与合成探针，再打开既有数据库和设备。

`unread-messages --db PATH` 指定既有且 schema 完整的库；`--max-conversations N` 必须为正整数。`--max-seconds 0` 表示没有整批总时限，负数非法。`unread-reply --conversation KEY_OR_ITEM` 必须指定目标，只处理该会话，不扫描未读列表，也不补读完整历史；当前视口无 HR 入站时会有界上滑到最近入站视口。回复至多发送一次；顶部动作按授权执行，输出状态包括 `sent`、`no_reply`、`not_found`、`blocked`、`unknown`。

### 顶部动作与清理

`chat-shortcut` 是独立入口（当前聊天单次入口），不读数据库、不调用 LLM，也不并入未读批次。七个 action 为 `resume`、`confirm-resume`、`wechat`、`confirm-wechat`、`phone`、`confirm-phone`、`cancel`；`--expect-conversation` 只能与 `cancel` 一起用（仅用于 `cancel`）。

`cleanup` 必须在 `--dry-run` 与 `--delete` 中显式二选一，缺省为 `mode_required`，同时提供为 `dry_run_delete_conflict`。其他工作流不支持这两个选项，返回 `dry_run_unsupported` 或 `delete_unsupported`。`--dry-run` 只读扫描，不写库；默认保留期为严格超过 7 天，未读未知或未读会话不进入候选。`--delete` 打开既有库，按当前代码的严格超期 HR 与可确认身份筛选，未读标志本身不阻止候选，并先审计再删除。删除结果 `unknown` 或 `not_performed` 会停止批次，不重试。

### Inbox、画像、市场、调度与查询

- `inbox list/show/dismiss/supplement` 是本地命令；list 不含正文，show 展示指定正文并是 stdout 正文唯一例外。`dismiss` 必须且只能给 `ITEM` 或 `--followup-id N`，关闭具体待办并留审计。`inbox list --needs-review` 同时列出持久未读审核项（`item_id` 形如 `review:<id>`，脱敏、不含正文或身份明文），`inbox show review:<id>` 可查看，`inbox dismiss review:<id> --note ...` 在用户确认后幂等关闭并保留审计（`dismiss` 只关闭待办/审核项并留审计，不会自动解除 `unknown_quarantine`，也不写 profile）。`supplement` 导出本地缺失事实问题或按确认答案回写，不发送消息、不关闭 pending：`profile pending [--db <PATH>] [--profile <path>] --out data/profile/pending.json` 汇总待补问题生成模板，用户填入 `{"answers":[{"fact_id":"...","text":"...","confirmed":true}]}` 后运行 `python -m cli inbox supplement --answers-file <FILE> --profile <path>` 回写 profile 并生成 canonical ResumeData JSON；用户已明确同意用于回答的稳定事实直接作为已确认事实写回，不要求再次确认是否可用；未确认答案不得标为 `answerable`。`verify/reply/reconcile` 是设备命令；默认总预算 90 秒。`inbox reply` 发送人工回复并保留聊天/发送记录，本身不写 profile；`reconcile` 仅对 `unread_resume` 类型 unknown 只读取证/判定并原子收敛本地待办记录，设备侧不重放原动作，不能替代只读核对（一般待办用 `inbox verify` 只读核对）。
- `profile init/import/apply/render/pending/extract` 不操作设备，用于本地画像维护（不是纯本地：只有 `extract` 会调用受限 LLM）；`extract` 仅从人工已核验的 `inbox reply` 发送记录抽取待确认候选，不能抽取普通对话、Inbox note 或未读模型草稿，不自动写画像；普通对话/资料补充的候选整理走 `resume-interview` 或 `python -m cli profile import --from <FILE> --out <候选>`；`apply` 必须显式 `--confirm-ids`（仅用户明确全选时用 `--confirm-all` 并提醒核对数字/日期）确认后才写入 `answerable` 事实，未确认内容保持 `needs_human`。画像初始化、资料核实与简历深流程转到 `resume-interview`。
- 交互后 profile 更新闭环：以下任一交互只要带出可能沉淀的新个人事实/答案，agent/bot 必须主动用白话、脱敏询问是否把这部分内容整理进 profile 供下次自动回复引用（一次只问与本次新增事实相关的问题，不粘贴真实画像/聊天正文/凭据；该询问只是事实沉淀确认，不是启动审批，不阻止或拖延已下达命令）：`inbox reply` 人工回复 HR 成功后（无论自动审核是否触发，回复带出新事实/答案时）；`inbox show` 的 `missing_fact_keys`、`profile pending` 或 HR 新消息提出个人问题时用户给出答案/补充；`auto run` 返回 `needs_user`/`review_required`/`unknown_quarantine`/`device_disconnected` 或 Inbox 有 `review:<id>` 待审核项时，用户的解释、纠正或决定中带出的新事实/偏好/关键信息；处理 Inbox 待办/审核项（`inbox dismiss --note`、`inbox verify`、`inbox reply`、`inbox reconcile` 等）时用户说明的原因、补充的答案或纠正的事实；普通对话中用户主动提供或更正个人事实、经历、技能、期望、可面试时段等（如 `years_experience`、`salary_expectation`、`interview_availability` 或其他可答事实）。`inbox reply` 本身不写 profile。用户同意时按来源生成待确认候选：人工已核验 `inbox reply` 记录用 `python -m cli profile extract --db PATH --profile PATH`；缺失事实用 `inbox supplement` 导出问题或 `profile pending` 模板 + `--answers-file` 回写；普通对话/其他资料用 `resume-interview` / `profile import` 等候选流程。候选必须完整回显/完整展示给用户确认；只有用户明确确认哪些事实可用于回答后，才运行 `python -m cli profile apply --candidates <候选> --confirm-ids <ids> --profile PATH` 写入 `answerable` 事实，未选中保持 `needs_human`；`--confirm-all` 仅用户明确全选时使用并提醒核对数字/日期。绝不自动 apply 或写入 profile，不把抽取结果或候选当已确认事实，不从未读模型草稿生成候选（未读模型草稿不是事实来源）。确认写入后，下次未读自动回复才可引用这些已确认事实。用户拒绝时 profile 保持不变、不生成候选、仅保留本次聊天/发送记录，不把未确认内容写成 `answerable`，也不在后续同一未变内容上反复追问或自动写入。
- `market analyze` 分析既有岗位样本，产出报告；`market html-verify` 校验外部 agent 页面。市场分析的详细流程转到 `job-supervisor`。
- `auto plan` 只读计算建议；优先级为 unread > new-jobs > cleanup（未读 > 新职位 > 清理）。`auto run` 启动 supervisor 并调用已有工作流，具有真实设备/业务副作用；unknown 会隔离该动作并切只读。未读没有整批总时效，具体预算规则以 CLI 和模块索引为准。自动运行和未读自动回复都不会自动写入 profile；新事实仍走交互后的主动询问、候选回显与用户确认流程。
- `auto run` 的非静默停机：未读非完成结果分为 A（系统/执行问题，同轮有界重试，耗尽后转 `needs_user`）、B（意图/人工判断，不重试，进 Inbox 待审核）、C（需用户确认，不重试）、unknown（隔离只读待核对）与 device（设备断开）。单行 JSON 与 journal 输出 `needs_user`（`required`、`category`、`kind`、`reason`、`options`、`review_ids`、`review_count`）、`review_required`、`stopped_reason`、`pending_reviews`，halted 退出码 1；**不阻塞 stdin/TTY 提问**。`needs_user` 或 `inbox list --needs-review` 有 `review:<id>` 项时，agent/bot 必须先用白话向用户说明原因和选项、等待用户明确选择，再按选择调用 `inbox dismiss review:<id> --note ...`/`doctor check`/`inbox verify`/`inbox reconcile` 并重跑 `python -m cli auto run --serial SERIAL`；不得静默停止、不得替用户自动批准，也不得在审核项未处理时继续 `cleanup --delete`/`new_jobs`；停机交互中用户提供新的个人事实/偏好时，同时按上方 profile 更新闭环主动询问并走候选确认流程，不改变停机处理边界和重跑顺序。
- `query jobs` 只读查询既有库，不创建或初始化数据库；参数有 `--db`、`--limit`、`--platform`；`--pending` 虽在 CLI 参数中暴露，但当前 handler 没有应用它，历史 pending 会话查询已下线。

## 实机验证与确定性验收边界

任何真实设备工作流都从仓库根目录的正式 CLI 启动。新用户路径：先按开头白话导航做只读 `doctor check` 与设备确认，再运行对应的正式 workflow CLI（如 `python -m cli workflow unread-messages`）；用户面不要把内部协作步骤放进新用户操作顺序。验收通过以确定性验收门禁为准（工作流合同测试、固定页面回放测试、直连手机设备层测试、离线合成黄金集），不依赖真实手机、真实 HR 回复或真实职位状态；真实 BOSS 手机运行只作现场观察、发布冒烟与问题发现，不作为验收通过必要条件，不把离线/合成结果冒称为“真机通过”。如需在允许的手机上做现场观察，另行按维护流程先通知协调端（实机操作前先通知协调端，用户确认设备可用不能替代这项通知），再只读 `python -m cli doctor check`、再正式 workflow CLI（`python -m cli workflow unread-messages --serial SERIAL`）。记录逐项写明入口、是否实际运行、各确定性门禁结果与可选真机现场观察，未运行就写“未运行”，未覆盖/未收口项如实列出（当前验收状态含 R3 正式评估未达门槛并按用户 2026-12-25 决定记录豁免、不等同于通过，R4 设备层完成，CI 云端待确认，以 `docs/job-agent_测试验收体系_说明.md` 为准），不得把计划命令写成已执行。沟通、发送或删除结果 `unknown` 时保留现场和审计状态，不重放、不自动重试，也不要再次点击确认；可只读核对实际状态；`inbox reconcile` 仅适用于 `unread_resume` 类型 unknown，只读取证/判定并原子收敛本地待办记录，设备侧不重放原动作，不能替代只读核对（其他 unknown 不套用 reconcile；提及 `inbox reconcile` 时必须限定为仅 `unread_resume` 类型 unknown 的只读收敛，不泛用到其他 unknown，也不能说它会重放设备动作或替代只读核对）。工作流离线检查放在本机忽略目录，不提交可执行验收脚本；不得把内部 workflow/device/BossActions/数据库写入 API 当作实机入口。

首次使用无画像时：①先在仓库根目录运行 `doctor check`；②转 `resume-interview` skill 初始化画像并确认资料（不要根据示例编造个人资料）；③再回到正式 workflow CLI。已有画像也不能跳过首次环境检查。

## 按需源码参考

- [doctor 命令、探针与修复](references/doctor.md)
- [BOSS facade 源码合同](references/boss-actions.md)
- [数据库结构与只读查询](references/database.md)
- [模块分层与验证约定](references/development-conventions.md)
