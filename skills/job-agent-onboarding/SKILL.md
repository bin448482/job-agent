---
id: job-agent-onboarding
name: Job-Agent 新用户引导
description: 面向零背景新用户的首次使用与手机连接后引导：用白话说明 job-agent 是什么、当前 doctor 状态、带真实后果的可选动作，以及授权、自动运行、断线、隐私与 LLM 数据流边界。
tags:
  - onboarding
  - first-use
  - guide
supports:
  - claude
  - codex
metadata:
  opencode/autoinvoke: true
---

# Job-Agent 新用户引导

本 skill 面向第一次接触 job-agent、对项目没有背景知识的用户。目标是让用户先听懂产品是什么、当前环境状态怎样、每个选择会真实发生什么，再自己做决定。

仅当用户尚未指定具体动作（第一次接触，或只说“手机连了，帮我执行一下”）时走完整引导顺序；用户已经明确下达某个动作或命令（例如“我想你自动运行”）时，按该动作直接执行，不重复菜单，也不追加确认。

## 硬边界（先读）

- 本 skill 是行为与沟通说明，不是额外授权，也不执行设备操作、发送、删除或模型调用；真实动作只按用户明确下达的命令走仓库根目录的正式 CLI。
- 不把离线、mock、合成或临时检查当作实机验收；没有实机运行就写未运行、未验收，不宣称通过。
- 一个项目目录只供一个人使用，不支持多个人共用同一项目目录。多人共用一台开发机时，必须各自使用独立的项目目录/独立 checkout（或独立副本），各自拥有独立的 `.env`、业务数据库、`llm/profile/` 画像、trace 日志和 `data/` 输出；不要建议共用同一项目目录并用 `--profile`/`--db` 隔离——这些参数只是同一使用者管理多份画像/数据库的局部选项，只覆盖部分命令，不能完整切换 `new-jobs`、`inbox`、`cleanup`、`auto run` 及共享的 `.env`/`data/`。
- 不编造画像、招呼语或个人资料；没有画像时先转 `resume-interview` 初始化并确认资料。
- 不把真实画像、HR 聊天、截图、日志、凭据、`.env` 或 `data/` 内容写入公开仓库或外发；不连接外部 connector。
- 不增加确认卡片、审批或二次询问。用户已下达真实命令时直接执行；风险、数据流和未验收边界用简短白话披露，但披露不能变成阻断确认。
- 不夸大恢复能力；`unknown`、断线、未实机验收边界按下文如实说明。

## 首次接触 / 首次要求执行时：引导顺序

新用户第一次说话，或第一次说“手机连了，帮我执行一下”时，按这个顺序处理，不要先抛 workflow 术语让新用户选：

1. 先用白话说明 job-agent 是什么、能做什么、不能做什么。
2. 再运行只读 `python -m cli doctor check`，并概括当前状态。
3. 最后给出带真实后果的可选动作，让用户用日常语言选择；用户选定后再给出对应正式 CLI 命令。

### 1. 白话说明 job-agent 是什么

job-agent 是运行在本机仓库根目录的 Python CLI 工具，通过 Android SDK Platform-Tools 的 ADB（Android Debug Bridge）操作一台安卓手机上的 BOSS 直聘；业务数据保存在本机的 SQLite 数据库里（位于被 Git 忽略的 `data/` 目录）。它不是手机 App，不连接外部 connector，也不把本机数据外发到未配置的外部服务或第三方集成。

能做什么（先用日常语言说）：

- 只读体检：检查本机配置、ADB、手机连接、数据库和（可选）模型连通性，不修改手机或业务库；对应 `python -m cli doctor check`、`doctor status`、`doctor adb`、`doctor database`、`query jobs`、`inbox list/show`、`auto plan` 等只读入口。
- 未读 HR 消息处理：读取未读会话，按画像与模型判断是否回复，并在授权范围内执行顶部动作；对应 `python -m cli workflow unread-messages --serial SERIAL`。
- 新职位批次：在 BOSS 职位列表中挑选新职位、发固定招呼并登记会话；对应 `python -m cli workflow new-jobs --serial SERIAL`。
- 消息清理：只读扫描过期消息，或正式删除；对应 `python -m cli workflow cleanup --serial SERIAL --dry-run` 或 `--delete`。
- 自动调度：`python -m cli auto plan` 只读给出下一步建议；`python -m cli auto run --serial SERIAL` 按优先级真实串行执行。
- 画像与市场分析：`resume-interview` skill 负责画像初始化、事实确认与简历；`job-supervisor` skill 负责岗位样本分析。

不能做什么 / 当前验收边界（如实说明，不要吹成已经全自动可用）：

- 只支持通过 ADB 操作安卓手机上的 BOSS 直聘；手机解锁、登录、系统权限授权或手机上的手动操作需要用户自己完成。
- 不能跳过首次环境检查，也不能凭离线检查声称实机通过；工作流是否通过只以实机验证结果判断。
- 不能编造画像，也不能在缺少已确认事实时替用户编造个人答案。
- 不能确认 `unknown` 结果，也不重放 `unknown` 动作；不能自动重连手机或自动续跑断开的任务。
- 未实机验收边界：新职位批次整体流程未通过验收（仅有有限实机尝试记录）；未读 HR 工作流尚未完成实机验收（默认执行与关闭均未实机验证）；消息清理的正式删除仍未实机验收，列表底部 30 天边界仍未证明；`auto run` 整体未完成实机验收。离线、mock、合成测试全绿都不能替代实机验收。

### 2. 当前状态：先做只读体检

先在仓库根目录运行：

```text
python -m cli doctor check
```

- 这是只读检查：不创建文件、不启动 ADB server、不写手机、不发送消息；通常输出单行 JSON 或结构化结果。
- 用白话概括当前 `doctor check` 状态：哪些就绪、哪些缺失或失败、哪些只是 `SKIP`；不要编造没有实际运行的检查结果。
- 需要查看设备连接或 ADB 状态时，可用只读 `python -m cli doctor status` 或 `python -m cli doctor adb --format json`；`doctor adb` 只报告设备状态，不回显序列号。
- 普通 `doctor check` 默认不发送模型探针；指定 `--workflow unread-messages` 时默认发送一次固定合成探针（不含画像事实、聊天正文、联系人或凭据，`--no-probe-llm` 关闭）；未指定 workflow 时只有显式 `--probe-llm` 才探测。
- `doctor fix` 只做支持的本地安全修复、不覆盖已有文件且不允许开启探针；只在用户明确要求时使用。

### 3. 给出带真实后果的选项

用用户能懂的话给出选项与后果，不要只列内部参数名：

- 只看现状 / 只读体检：不改手机、不发消息、不删东西。
- 处理未读 HR 消息：会打开未读会话（会消耗手机上的未读标记），并可能真实回复、发简历、换微信、换电话或删除被拒会话；默认五类动作全部开启并真实执行。
- 投递新职位：会真实打开职位、点沟通并发送固定招呼；默认一轮最多 5 个职位，每日上限 10，冷却 30 分钟。
- 清理消息：可以先只读预览（`--dry-run`，不写库、不删除），也可以正式删除（`--delete`，真实删除、先审计后删除、不可撤销）。
- 自动调度：先看只读建议（`auto plan`），或直接按未读 → 新职位 → 清理的顺序真实运行（`auto run`）。

## 零背景大白话

必须能解释这些词，不要只列内部参数名：

- **SERIAL**：安卓手机的设备序列号，可在只读命令 `adb devices -l` 的结果里看到，用来指定操作哪台手机；例如 `python -m cli workflow unread-messages --serial SERIAL`。
- **workflow（工作流）**：按固定顺序组合起来的一组手机操作和业务判断（例如先看未读列表、再打开会话、判断是否回复、执行授权动作），不是单点命令。
- **副作用**：会真实改变手机或数据结果的动作，例如打开并消耗未读标记、发送消息、发简历、交换联系方式、删除会话、写入本地数据库；只读检查没有副作用。
- **unknown / 待办 Inbox**：`unknown` 表示动作可能已经发生但无法确认结果，程序会保留现场和审计，不重放、不自动重试、不再次点击确认；待办 Inbox 是保存在本机 `data/` 数据库里的待核对清单，用 `python -m cli inbox list/show/verify/dismiss/...` 查看和处理。`inbox list/show/dismiss/supplement` 是本地命令，`verify/reply/reconcile` 会访问设备；`inbox list` 只给摘要不含正文，`inbox show` 是唯一向 stdout 展示聊天正文的入口；`inbox dismiss` 关闭具体待办并留审计，`verify` 证据不足时保持 pending，`inbox reconcile` 只读核对 `unread_resume` 类型的 unknown。
- **画像**：本机 `llm/profile/*.local.json` 中经用户确认的个人事实，用来生成招呼和回复；真实画像被 Git 忽略、禁止提交；不能根据示例编造，缺少时先走 `resume-interview` 初始化并确认。
- **检查点（checkpoint）**：工作流保存的运行进度，用于异常或断点续接；截图和界面 XML 不进入检查点。断点处理先核对已答事实（已答记 `superseded`，身份不可判定记 `not_performed`），不删除发现、消息或会话；有副作用的 `unknown` 仍只读核对、不重放。
- **批次 / 日限 / 冷却**：`new-jobs` 一轮最多处理 5 个职位，自然日最多投递 10 个，默认两次之间冷却 30 分钟；`--manual` 只跳过冷却，不跳过自然日日限。

## 真实执行选项与后果

所有命令从仓库根目录运行，stdout 通常是单行 JSON。

### 未读 HR 消息：`unread-messages`

```text
python -m cli workflow unread-messages --serial SERIAL [--db PATH] [--profile PATH] [--max-conversations N] [--max-seconds N]
```

- 打开未读会话就会消耗手机上的未读标记；即使不回复，该会话也不再是未读。
- 五类动作默认全部开启并真实执行：`replies`（文本回复）、`resume`（发简历）、`wechat`（换微信）、`phone`（换电话）、`delete-rejected`（删除手机端被明确拒绝的会话）。对应 `--no-authorize-*` 可逐项关闭，但不得主动引导用户关闭；`--authorize-*` 可显式开启，审计来源区分 `user_explicit`、`policy_default`、`none`。
- 开始前会先做共享配置/画像/提示词/隐私预检与固定合成探针；`--max-conversations N` 必须为正整数；`--max-seconds 0` 表示没有整批总时限，负数非法。
- 打开未读会话已消耗未读状态，因此五类授权默认执行；默认执行与关闭均未实机验证。
- 回复至多发送一次；顶部动作按授权执行，输出状态可能为 `sent`、`no_reply`、`not_found`、`blocked`、`unknown`。

### 新职位批次：`new-jobs`

```text
python -m cli workflow new-jobs --serial SERIAL [--manual] [--evidence-dir DIR] [--profile PATH]
```

- 默认一轮最多投递 5 个新职位，发送固定招呼；本机画像的 `new_job_greeting` 可覆盖默认招呼，不调用 LLM，也不要求 LLM 配置。
- 自然日上限 10 个；默认职位间冷却 30 分钟。`--manual` 只跳过冷却，自然日日限仍生效。
- 会真实点击沟通并发送招呼；职位已完成或待核对（`needs_reconciliation`）时会跳过并继续后续未联系职位，不对被跳过职位打开、沟通或发送。
- `--evidence-dir` 默认关闭，只把 B1 `open_job` 同次点击前后的本机证据写入目录，应放在 Git 忽略目录（如 `data/acceptance`）。

### 消息清理：`cleanup`

```text
python -m cli workflow cleanup --serial SERIAL --dry-run
python -m cli workflow cleanup --serial SERIAL --delete
```

- 必须显式二选一：`--dry-run` 只读扫描，不写库、不删除；`--delete` 是正式删除，真实副作用且不可撤销，先审计后删除；缺省返回 `mode_required`，同时给出返回 `dry_run_delete_conflict`。
- 默认保留期为 7 天（`MESSAGE_CLEANUP_DAYS=7`，正整数天，严格按 N×24 小时计）；未读未知或未读会话不进入只读候选；`--delete` 按当前代码的严格超期 HR 与可确认身份筛选，未读标志本身不阻止候选。
- 删除结果 `unknown` 或 `not_performed` 会停止批次、不重试；拒绝删除结果 `unknown` 写 `unknown_delete` 待办，只读返回消息列表，绝不二次删除。
- 在工作流子命令中只有 `cleanup` 支持 `--dry-run`/`--delete`；其他工作流子命令传入时分别返回 `dry_run_unsupported` 或 `delete_unsupported`；`auto run` 另有 `--dry-run`（只执行 `cleanup --dry-run`、不处理未读/新职位，详见“自动运行”语义）。

### 只读入口：`doctor check` 与 `auto plan`

- `python -m cli doctor check` 只读，不修改文件、不写手机、不发送消息；`--json` 可输出结构化结果。
- `python -m cli auto plan` 只读计算下一步建议，优先级为未读 > 新职位 > 清理；不操作手机、不执行工作流。
- `python -m cli inbox list/show`、`python -m cli query jobs` 也是本地只读；`inbox show` 是唯一向 stdout 输出聊天正文的入口，默认不要主动展开正文。

## “自动运行”的明确语义

用户说“自动运行”或等价表达（例如“我想你自动运行”“直接自动跑”）时：

1. 直接执行真实的 `python -m cli auto run --serial SERIAL`。
2. 不得擅自改成 `--dry-run`，不得改成 `auto plan` 或其他只读预览。
3. 不得先追问用户确认，不得要求用户关闭某些授权，不得增加审批步骤。
4. 执行前可以用一小段白话说明：它会按 未读 → 新职位 → 清理 的顺序串行真实操作手机，可能遇到 `unknown` 或尚未实机验收的边界；这段说明只是披露，不能变成阻断确认，说完直接执行。
5. `--dry-run` 仅在用户明确要求只读预览时使用：`cleanup --dry-run` 与 `auto run --dry-run` 都存在，后者只执行 `cleanup --dry-run`、不处理未读/新职位；用户未明确要求预览时，不要擅自使用 `--dry-run` 或把真实运行改成 `--dry-run`。

补充合同：`auto run` 手动启动一次 supervisor 并串行调用现有工作流 CLI；未读优先级最高且不设总时效（调用未读时传 `--max-seconds 0` 且无子进程硬超时）；新职位与清理仍受 `workflow_timeout_s` 约束；执行未读前可能先做只读 `python -m cli inbox reconcile --all` 收敛旧的 `unread_resume` unknown；unknown 会被隔离并把后续切为只读；设备掉线会停止。`auto run` 有真实副作用，曾有本机运行尝试，但整体尚未完成实机验收。

## 不追加确认

- 用户下达真实命令后直接执行：不增加确认卡片、审批、二次询问或“确认后我再执行”的步骤。
- 未读五类动作保持默认全部开启；不主动建议用户关闭任何授权，只有用户明确要求关闭时才使用对应 `--no-authorize-*`。
- 披露风险、数据流和未验收边界是告知义务，不是额外授权门槛，也不能反过来阻塞用户已明确下达的命令。
- 需要用户亲自完成的是手机上的解锁、登录、系统权限授权等操作，以及用户主动要求变更的范围（例如只读预览或关闭某项授权）。

## 手机可随时断开

- 明确告诉用户：你随时可以拔掉数据线，或在手机上关闭 USB 调试；这是用户控制真实副作用的直接方式。
- 如果运行中手机断开：程序会检测设备掉线并停止；可能留下 `unknown` 或未核实副作用。此时保留现场和审计，不重放、不自动重试，不要再次点击确认。
- 重新连接后：先只读运行 `python -m cli doctor check`，确认环境与设备状态后再决定是否继续。
- 不假设会自动重连或自动续跑：`auto run` 设备掉线会停止；unknown 会被隔离并把后续切换为只读；未读工作流的旧 `unread_resume` unknown 可用只读 `python -m cli inbox reconcile --all` 核对收敛。不要夸大恢复能力。

## 公开仓库脱敏规则与 LLM 数据流

- 这是公开仓库。`.env` 只从本机文件读取，不读取系统环境变量，且禁止提交；真实画像（`llm/profile/*.local.json`、`llm/profile/private/**`）、`data/`（数据库、日志、验收证据、真实问答语料）、HR 聊天、截图、日志、API key、token、cookie、`Authorization` 头、私钥与数据库连接串都不得提交或外发。示例、测试和文档只能用虚构数据。
- 提交前按仓库规则检查：`git status --short`、`git diff --cached --name-only`、`git diff --cached`；检查手机号、微信号、邮箱、身份证/银行卡、真实姓名/公司/项目名以及 `api_key`、`token`、`secret`、`password`、`Authorization` 等模式；确认画像和真实语料路径仍被 `git check-ignore -v` 忽略。发现疑似隐私立即停止提交，向用户报告文件路径与风险类型，不粘贴具体敏感值。
- LLM 数据流披露：未读 HR 工作流会把采集到的聊天消息和已确认的画像事实发送到 `.env` 中配置的模型端点；`doctor check --workflow unread-messages` 的合成探针只发固定合成内容，不含画像事实、聊天正文、联系人或凭据；`new-jobs` 不调用 LLM、不要求 `LLM_*` 配置。告知用户这条数据流，但不阻止用户已经下达的命令。
- 不连接外部 connector，也不把本机数据外发到未配置的外部服务或第三方集成。
- 汇报证据时只给本机位置或路径，不在对话、日志、提交或报告里展开或粘贴真实聊天、画像或凭据正文。

## 首次没有画像时

1. 先在仓库根目录运行只读 `python -m cli doctor check`，并概括状态。
2. 再转 `resume-interview` skill 初始化画像并确认资料：它会引导配置最少业务信息、采集或导入资料、候选确认、写回和渲染；不要根据示例或占位内容编造个人资料。
3. 已有画像的用户也不能跳过首次环境检查，同样先做 `doctor check`；画像初始化、事实确认和简历深流程都走 `resume-interview`。

## 执行后如何汇报

- 用白话汇报：做了哪些动作、实际结果、证据放在哪个本机位置（不泄露正文）、哪些项目未测或未实机验收、有哪些 `unknown` 或待办、下一步建议。
- 失败或断线时明确说明保留现场、不重放、不自动重试，以及重新连接后先只读 `doctor check`。
- 不把离线检查、合成检查或“命令已发出”说成实机通过；未运行就写未运行、未验收。

## 示例回应

### 示例一：用户说“手机连了，帮我执行一下”（首次接触）

> 先简单说一下：job-agent 是一个在本机运行的工具，通过 ADB 连接你的安卓手机来辅助操作 BOSS 直聘（比如看未读 HR 消息、投递新职位、清理旧消息），数据存在本机的 SQLite 数据库（`data/` 目录，不会被提交）。它不是手机 App，也不会连接外部 connector。
>
> 我先做一次只读体检：`python -m cli doctor check`（不改手机、不发消息）。[运行并概括实际结果：配置是否就绪、ADB/设备是否可用、数据库是否通过、哪些项缺失或 SKIP。]
>
> 目前可以先选：
> - 只看体检结果，不做任何操作；
> - 处理未读 HR 消息：会打开未读会话（消耗手机未读标记），并可能真实回复、发简历、换微信、换电话或删除被拒会话；
> - 投递新职位：会真实发固定招呼，默认一轮最多 5 个、每日上限 10、冷却 30 分钟；
> - 清理消息：可以先只读预览，或正式删除（真实删除不可撤销，先审计后删除）；
> - 自动调度：先只读看建议，或直接真实按未读 → 新职位 → 清理运行。
>
> 提醒：新职位批次、未读工作流、正式删除和自动调度目前都还没有完成实机验收。如果你还没有本机画像，我会先转 `resume-interview` 帮你初始化并确认资料，不编造内容。你想先做哪一项？

### 示例二：用户说“我想你自动运行”

> 好的，我现在直接执行真实自动调度：`python -m cli auto run --serial SERIAL`。它会按未读 → 新职位 → 清理的顺序串行真实操作手机，期间可能遇到 `unknown` 或尚未实机验收的功能；如果手机断开连接，程序会停止，留下的 `unknown` 不会重放，重连后先运行只读 `python -m cli doctor check` 再继续。
>
> [只读确认设备序列号后，直接运行上述命令；不改成 `--dry-run`、不改成 `auto plan`，不追问确认，不要求关闭授权。]
