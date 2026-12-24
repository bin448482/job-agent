# job-agent 新用户引导说明

面向第一次接触 job-agent 的零背景新用户和维护者：说明首次接触怎么被引导、默认策略、各工作流真实边界、手机断开与 unknown 处理、隐私数据流，以及执行后如何汇报。本文与 `job-agent-onboarding` skill（`skills/job-agent-onboarding/SKILL.md`）描述同一套引导语义，二者冲突时以本文和当前 CLI 合同为准。人工操作步骤、每步预期结果、常见失败与入口选择见 [新用户使用说明](job-agent_新用户使用说明.md)。

## 一、这是什么、需要准备什么

job-agent 是运行在你自己电脑上的求职助手：通过命令行和 ADB 操作你连好的安卓手机，在 BOSS 直聘上找职位、发固定招呼、读 HR 消息、整理待办，并把每一步记进本机 SQLite 数据库，方便事后核对。它不投递到远程服务器，数据默认留在本机被忽略的 `data/` 和 `.env` 里。

首次使用需要准备：

- **Python 3.13 与项目虚拟环境 `.venv`**：依赖装在 `.venv` 里，和系统 Python 隔离。安装命令见 [README 快速开始](../README.md#快速开始)。
- **Android SDK Platform-Tools（ADB）**：手机通过 USB 连接，`adb devices -l` 能列出目标手机。
- **一台开启 USB 调试的安卓手机**：首次连接需在手机上允许 USB 调试，`adb devices -l` 中目标状态应为 `device`。
- **仓库根目录的 `.env` 配置文件**：从 `.env.example` 复制，只读取该文件、不读取系统环境变量；`.env` 已被 git 忽略。未读 HR 需要其中的 `LLM_*` 配置，新职位固定招呼不需要。

引导入口是 `job-agent-onboarding` skill（`skills/job-agent-onboarding/SKILL.md`）；bot / agent 第一次接触新用户时按该 skill 的流程引导，而不是让用户先记内部 workflow 名称。

## 二、首次接触引导流程

纯问候/无背景表达（“你好”“我该做什么”“怎么开始”“第一次用”）同样进入完整引导；未提手机时先只读体检再分流，不默认已连机。打开后的顺序：

0. **环境还没备好先停**：用户表示还没装环境，或运行 `python` 报 `No module named cli`、缺 `.env`、找不到 `python` 时，先停在准备步骤：在仓库根建 Python 3.13 `.venv`、装依赖、装 Android SDK Platform-Tools（ADB）、手机开 USB 调试、从 `.env.example` 复制为 `.env`（只从该文件读取、不读系统环境变量）；`doctor fix` 只在 CLI 能运行后用于本地安全修复，不跳进 workflow。
1. **先白话说明能做什么、不能做什么**：用一两句说清这套工具会真的操作手机、可能真的发消息和删会话，以及当前整体尚未完成实机验收。
2. **先看只读状态**：先跑只读的 `python -m cli doctor check`，把环境是否就绪、设备是否连上告诉用户；这一步不碰真实 BOSS 流程。默认输出是多行文本（`--json` 才单行结构化）；退出码 0=没有要修的发现（可含 SKIP）、1=有 ERROR、2=有 CONFIG_ERROR；`PASS`=已查且就绪、`SKIP`=前置未满足没查（不代表通过也不代表已修）、`CONFIG_ERROR`/`ERROR`=需处理。逐项白话解释，不只贴英文码；任一非 PASS 先按映射修一项、重跑只读检查，不直接跑 workflow。
3. **用白话选项让用户选（每个带前置）**：把入口组织成“体检 / 未读 HR / 新职位 / 清理 / 自动运行”这类日常说法，并在每个选项后说明前置与真实后果（见第四节）。不要一上来就让新用户挑 `unread-messages`、`new-jobs`、`cleanup` 这种内部命令名。无画像时先转 `resume-interview` 初始化并确认，完成后再回体检复检选动作，不先抛五选一。
4. **再解释常用词**：`SERIAL`（手机序列号，来自 `adb devices -l` 第一列，是占位符、不得编造）、unknown（结果不明，如点了发送却看不到回显）、Inbox / 待办（程序拿不准、留给用户核对的事）、画像（本机资料库，只有用户确认过的事实才用于回复）、副作用（真的会改变手机状态，如发消息、删会话）、检查点（程序中途停下存的进度，下次接着跑）、探针 probe（固定合成连通性测试）、预检 preflight（开工前只读检查）、schema（数据库结构）、trace（操作日志）、IME（输入法），以及 `sent`/`no_reply`/`blocked`/`not_found` 等结果码。

体检失败 → 下一步（摘要，完整表见 SKILL）：缺 `.env`/配置错误先从 `.env.example` 复制补齐；数据库文件/目录或 ADB server 本地问题在用户明确要求/排查后用 `python -m cli doctor fix`；设备无输出/`unauthorized`/`offline`/多台走手机分支（开 USB 调试、点允许、重连、按序列号确认目标）；画像缺失转 `resume-interview`；探针在普通 check 默认不发（SKIP 不是故障），`--workflow unread-messages` 默认合成探针（`--no-probe-llm` 关闭），其他检查需显式 `--probe-llm`，`fix` 不允许探针。

没有手机也能先做本地事项：只读体检、`inbox list` 看待办摘要/`inbox show` 看指定详情（唯一展示正文入口，汇报不贴正文）、初始化画像、有样本时市场分析；设备类动作等连上且画像/配置就绪后再做。

## 三、默认策略（用户已确认）

以下为项目明确确认的默认行为，引导时按此执行，不要自行加码：

- **未读五类动作默认全部开启**：文字回复、发简历、换微信、换电话、删除明确拒绝的手机端会话，默认都真实执行。
- **不追加确认、不增加审批或确认步骤**：真实副作用执行不需要额外的“是否继续”确认，引导流程也不新设确认门槛。
- **用户说“自动运行”时直接真实执行**：直接运行 `python -m cli auto run --serial SERIAL`，不要把它改成 `--dry-run`，也不要先跑只读预览再等确认。只有用户明确要求“只读预览 / 先看看不执行”时，才使用 dry-run。

## 四、各工作流的真实边界

| 入口（前置） | 是否只读 | 真实边界 |
|---|---|---|
| `python -m cli doctor check`（推荐第一步，不需要手机） | 只读 | 检查配置、ADB、设备和工作流；`doctor check --workflow unread-messages` 默认带一条固定合成探针（不含业务数据），可用 `--no-probe-llm` 只做本地预检。检查不等于实机验收。 |
| `python -m cli auto plan`（做计划不需要手机；真实运行才需要） | 只读 | 只计算下一步建议，不执行任务。 |
| `python -m cli workflow unread-messages --serial SERIAL`（前置：连好手机 + 已确认画像 + `.env` 有效 LLM 配置） | 有副作用 | 打开会话就会消耗手机端未读标记（即使关掉发送类动作也一样）；五类动作默认真实执行；可用对应 `--no-authorize-*` 关闭某类（关闭后只判断和记账、不执行），但不主动引导用户关闭，只在用户明确要求时说明可逐项关闭。unknown 不重放。整体尚未实机验收。 |
| `python -m cli workflow new-jobs --serial SERIAL`（前置：连好手机；不需要 LLM 配置） | 有副作用 | 操作真实 BOSS 应用并可能发送固定招呼；默认一轮 5 个、每日上限 10、批次冷却 30 分钟，用固定招呼、不调用 LLM；默认招呼明确说明是求职者本人独立开发的求职智能体、非 BOSS 直聘官方功能，可在画像用 `new_job_greeting` 覆盖；`--manual` 只跳过冷却、不跳过每日上限。仅有限真机尝试，整批未通过实机验收。 |
| `python -m cli workflow cleanup --serial SERIAL --dry-run`（前置：连好手机） | 只读 | 只列名单、统计超期会话，不删除。 |
| `python -m cli workflow cleanup --serial SERIAL --delete`（前置：连好手机） | 有副作用 | 真的删除手机端超期会话：先清除并核验当前未筛选，再从可确认的最旧端向较新方向扫描；只删严格早于保留期、身份完整唯一且无 pending Inbox 待办的 HR 会话（未读状态不豁免）；每条先审计后删除，遇到 unknown 或明确未删除立即停手、不重试、不二次删除；不应用已读/未读筛选，也不恢复原筛选；本机数据库记录保留。`--dry-run` 与 `--delete` 必须显式二选一，没选返回 `mode_required`（只是提示、不是故障），同时给返回 `dry_run_delete_conflict`。保留期默认 7 天（`MESSAGE_CLEANUP_DAYS=7`，严格按 N×24 小时计），真实删除尚未实机验收，列表底部 30 天边界未证明。 |
| `python -m cli auto run --serial SERIAL`（前置：连好手机做真实运行） | 有副作用 | 用户说“自动运行”就直接真实执行（SERIAL 从 `adb devices -l` 第一列确认，不编造）：supervisor 先只读核对旧 unknown，再按未读 → 新职位 → 清理的顺序执行；未读任务不设整批时间上限（`--max-seconds 0`），新职位和清理仍受各自预算约束。整体未完成实机验收。 |

## 五、手机可以随时断开

- 用户可以在任何时候拔线或关闭 USB 调试，不需要先征得程序同意；中途想停也可以在终端按 Ctrl+C 或直接拔线，已发出的可能已经生效、停下后不重发。
- `adb devices -l` 连不上时按分支处理：无输出开开发者选项与 USB 调试并换数据线/USB 口；`unauthorized` 由用户在手机上点“允许 USB 调试”；`offline` 重连/重新授权；多台 `device` 时按第一列序列号确认目标再选 `--serial`。解锁、登录、系统权限授权只能用户自己完成；`SERIAL` 是第一列占位符，不得编造。处理后重跑 `adb devices -l` 与只读 `python -m cli doctor check`。
- 运行中断开连接会让当前步骤停止，或产生 unknown / 未核实状态；此时保留现场，不重放动作（发送、删除尤其不重放，因为第一次可能已经成功）。
- 重新连接后，先跑只读的 `python -m cli doctor check` 确认设备与配置就绪，再决定是否继续；不承诺自动重连或自动续跑，续跑由用户重新触发命令完成。

unknown 后正向顺序（有序）：停止点击不重放 → `python -m cli inbox list` 看待办摘要 → `python -m cli inbox show` 看该待办详情（唯一展示正文的入口，汇报不贴正文）→ 按类型只读核对（一般用 `inbox verify`，`unread_resume` 用 `inbox reconcile --all`）→ 仍不明保留现场等人工/用户决定。不夸大自动恢复能力；`dismiss` 只关具体一条待办并留审计（关本地待办记录，不撤回已发生的手机动作）。

## 六、隐私与数据流

- 仓库是公开仓库：`.env`、`data/`、真实画像、真实聊天、截图、日志、凭据都不得提交；示例只用虚构数据，详见 [贡献指南](../CONTRIBUTING.md) 与根 `AGENTS.md` 第六节。
- **单人单项目边界**：每个项目目录只归一个人使用，`.env`、业务数据库、`llm/profile/` 画像、trace 日志和 `data/` 输出都是该目录单份；多人共用一台开发机时必须各自独立的项目目录/checkout（或独立副本）和独立的 `.env`/数据库/画像/日志/`data/`。不要共用同一个项目目录后用 `--profile`/`--db` 隔离多人：这两个参数只是同一使用者管理多份画像/数据库的局部选项，部分工作流不支持按用户切换数据（例如 `new-jobs` 拒绝 `--db`，`inbox`/`cleanup`/`auto run` 也不能完整切换）。
- 未读 HR 工作流会把采集到的 HR 会话消息、以及用户已确认允许回答的画像事实，发送到 `.env` 中配置的 OpenAI 兼容模型端点；视觉审核需要图片时也可能发送当前页面截图。端点服务商的留存、训练、删除政策由服务商决定。
- 新职位固定招呼不调用 LLM；默认招呼和等待/回复披露句明确说明这是求职者本人独立开发的求职智能体、非 BOSS 直聘官方或内置功能；固定合成探针只发送预先写死的测试内容，不含业务消息、画像正文或凭据。
- 项目不连接外部 connector，不把本机数据转发到别处；所有业务数据默认只留在本机被忽略目录。

## 七、首次没有画像时

- 先跑 `python -m cli doctor check` 确认环境和画像文件状态。
- 没有可用画像时，转入 `resume-interview` skill 完成访谈、资料导入与事实确认；只有确认后的事实才会用于回复 HR。完成标志：已确认画像在位（哪怕先建空画像也要经渲染/预检说明可答计数为 0 的影响——个人问题只进入待办，不能据此回答工作年限/期望薪资/面试时段），完成后回体检复检（需要未读模型时用 `doctor check --workflow unread-messages`）再选动作；用户面只给白话路径与命令结果，内部校验文件只作 agent 内部依据。
- 未确认内容保持待人工确认，不拿去回答 HR。
- 交叉回路：市场分析建议补的事实先经 `resume-interview` 确认写入同一画像，再重跑市场分析复跑（映射可用 `--refresh-profile-map` 刷新）；无画像不先抛五选一。

## 八、执行后如何汇报

每次真实执行后，用白话向用户汇报，可直接抄下面 6 行模板逐行填实际结果：

```text
做了什么：<实际运行的入口与对象数，不写未运行的计划>
结果：<成功/跳过/unknown 的白话结论，带关键计数>
证据本机位置：<data/ 下的数据库、trace 或待办位置，不贴正文/凭据>
未测/未验收项：<哪些情形未实机验证，如实写未运行、未验收>
unknown/待办：<有无 unknown、Inbox 待办编号或摘要，下一步只读核对入口>
下一步：<先修哪一项/重跑哪条只读命令/等你确认什么>
```

要点：证据位置是本机 `data/` 下的数据库、trace 日志、Inbox 待办或证据目录（被忽略、不提交）；unknown / 断线处理按第五节（保留现场、不重放、重连先 doctor）；验收边界如实写单项观察还是完整实机验收，离线、假数据、自动测试和 CI 通过都不等于真机通过。

## 九、维护者同步要求

- 本文与 `job-agent-onboarding` skill 的引导语义必须一致；修改默认策略或工作流边界时，同步更新 skill、本文件、README 入口和各目录索引。
- skill 源在 `skills/job-agent-onboarding/SKILL.md`，运行时副本在 `.claude/skills/` 与 `.agents/skills/`，按 [Skill 管理与 Agent 配置指南](Skill管理与Agent配置指南.md) 同步。
- 合成评估案例在 `evals/skills/job-agent-onboarding/cases.json`，覆盖零背景首次引导、五类默认全开且无确认、真实 auto run、手机可断开 / unknown、隐私与数据流、验收边界与汇报，并新增纯问候、环境前置、序列号来源、体检失败映射、无手机无画像本地顺序、设备恢复、中途停止与 unknown 正向路径、术语与汇报模板等零背景场景。
