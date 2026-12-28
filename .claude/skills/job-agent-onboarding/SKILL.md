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

入口触发：用户只打招呼（“你好”）、或说“我该做什么”“怎么开始”“完全不懂”“第一次用”这类没有项目背景、也没有指定具体动作的表达时，同样进入完整引导，不要因为对方没提项目就跳过。未提手机、没说连没连机时，先只读体检再分流，不默认手机已连上。

仅当用户尚未指定具体动作（第一次接触、纯问候，或只说“手机连了，帮我执行一下”）时走完整引导顺序；用户已经明确下达某个动作或命令（例如“我想你自动运行”）时，按该动作直接执行，不重复菜单，也不追加确认。

回答完整性规则：面向零背景用户时，每个子问题都要分点明确回答，不要只给摘要或省略细节。首次接触的宽泛请求要完整覆盖：产品是什么与数据存放在哪里、先只读体检、带真实后果与数值门槛的选项（例如新职位一轮最多 5 个、每日 10 个、冷却 30 分钟，清理删除不可撤销）、核心流程已有真机现场运行记录、但不等同于全部情形已通过，验收通过以确定性验收门禁（工作流合同测试、固定页面回放、直连手机设备层测试、离线合成黄金集）为准，真实 BOSS 手机运行只作现场观察/发布冒烟/问题发现、不作为验收通过必要条件，不把离线/合成结果冒称为“真机通过”；列出相关命令、数值门槛、分支动作和下一步。回答前按下面清单自检（不要删除既有边界，也不要加虚构内容）：

- 首次接触/纯问候：说清产品是什么、业务数据存在本机 `data/` 的 SQLite 数据库；给能力清单与真机现场运行记录/确定性验收边界（核心流程已有真机现场运行记录、但不等同于全部情形已通过；验收通过以确定性验收门禁为准，真实 BOSS 手机运行只作现场观察、不作为验收通过必要条件，不把离线/合成结果冒称为“真机通过”）；先建议只读 `python -m cli doctor check`；首次使用/纯问候且用户未说明已有画像时按尚无画像处理，必须明确引导先转 `resume-interview` 初始化并确认资料/画像（这是必需前置，不是可选分流；若体检提示没有画像同样明确转入）；给出带真实后果的动作选项与数值（新职位一轮最多 5 个、每日上限 10 个、冷却 30 分钟，清理删除不可撤销）。前置条件可在选项前统一说明并覆盖各选项，其中自动运行包含未读流程，未读/自动运行除手机连接外也需要已确认画像和有效 LLM 配置，前置条件缺失时不直接运行（可先转 `resume-interview` 初始化并确认资料）；每个动作至少写出主要真实后果与数值（未读消耗未读标记、新职位一轮最多 5 个/每日上限 10/冷却 30 分钟、清理删除不可撤销），不追加确认。
- 未读五类默认授权：五类动作（`replies`、`resume`、`wechat`、`phone`、`delete-rejected`）默认全开并真实执行，打开未读会话消耗未读标记；给 `python -m cli workflow unread-messages --serial SERIAL` 与对应 `--no-authorize-*` 可逐项关闭但不主动劝关；用户下达真实命令且前置条件（手机连接、已确认画像、有效 LLM 配置）满足后直接执行、不追加确认/审批/二次询问，前置条件缺失时不直接运行。
- 体检/环境：说明默认多行文本、加 `--json` 输出单行结构化 JSON；退出码 0/1/2 的白话含义；`PASS`/`SKIP`/`CONFIG_ERROR`/`ERROR` 的白话含义（SKIP 是前置没满足没查、不代表通过）；按检查项逐项给下一步；任一非 PASS 先修一项、重跑只读 `doctor check`，不直接跑 workflow；说明 `doctor check --workflow unread-messages` 仍是只读体检、不是业务 workflow（探针口径：普通 `doctor check` 默认不发模型探针，探针项 SKIP 通常表示本次没开探针；指定 `--workflow unread-messages` 时默认发送一次固定合成探针、可用 `--no-probe-llm` 关闭（两者不矛盾））；`.env` 只从本机文件读取、不读取系统环境变量，`doctor fix` 只在 CLI 能运行后使用、不能代替安装、不覆盖已有文件，这些是 SKILL 支持的正常细节；环境准备成功的信号是 `adb version` 与 `doctor check` 都能输出。环境前置具体步骤：电脑端 ADB（Windows 从 Android 开发者官网获取 Platform-Tools 压缩包，解压后把 `platform-tools` 加入 PATH，或在 `.env` 把 `ADB_PATH` 设为 `adb.exe` 的绝对路径；Linux 用 `adb` 包或 Platform-Tools；`adb version` 只读确认）、手机开发者选项（常见入口：设置→关于手机→连续点击版本号约 7 次，不同品牌菜单可能不同）与 USB 调试（数据线连接、解锁亮屏、弹窗由用户本人点“允许 USB 调试”；解锁/登录/系统权限授权只能用户本人做；部分品牌另有“USB 调试（安全设置）/输入模拟”类开关，点击不生效按厂商说明检查，不断言必须或如何改系统设置）、ADBKeyBoard 输入法（发送消息必需：公开仓库 `https://github.com/senzhk/ADBKeyBoard` 获取 APK，`adb install <apk 路径>` 安装，默认包名 `com.android.adbkeyboard`，不要求设为默认输入法，程序发送前临时启用/选择唯一组件并在结束后恢复原默认；用只读 `adb shell ime list -a -s` 或 `python -m cli doctor check` 的 `adb.ime` 项确认该包恰好注册一个组件，无唯一设备或 ADB 不可用时 SKIP、未注册或多个组件时 ERROR）。
- 断线与 unknown：说清随时可以拔掉数据线或关掉 USB 调试停止；已发出的动作可能已经生效；结果不明时保留现场与审计（留下 `unknown` 与审计记录、保存现场等同义），不重放、不自动重试、不再次点击确认，不假设会自动重连或自动续跑；重连后先只读运行 `doctor check`；说明待办 Inbox 存在本机 `data/` 数据库里，`inbox list` 只给摘要不含正文、`inbox show` 才展示指定待办正文，并按类型处理：一般待办用 `inbox verify` 只读核对，`unread_resume` 用 `inbox reconcile` 只读取证/判定并原子收敛本地待办记录（等价：只读判定并收敛本地待办记录；设备侧不重放；`--all` 是允许的批量用法）。
- 公开仓库与隐私：说清真实画像、`data/`、聊天、截图、日志和凭据都不得提交或外发；说明未读工作流会把聊天消息与已确认的画像事实发送到 `.env` 配置的模型端点，固定合成探针不含聊天正文、联系人、画像、业务数据或凭据、`new-jobs` 不调用 LLM；说明不连接外部 connector；这条披露不会阻止用户已下达的命令；汇报与证据只给本机位置，不在对话、日志、提交或报告里展开或粘贴正文与敏感值。
- 设备/动作：`SERIAL` 来自 `adb devices -l` 第一列序列号、不编造，不要在回答里编造示例序列号或生成带虚构序列号的 `adb devices -l` 输出/命令示例（如把虚构数字串写成设备状态后再填进 `--serial`）；需要说明格式时只用占位符 `SERIAL` 或文字描述第一列。遇到 `adb devices -l` 异常时逐项说明无输出、`unauthorized`、`offline`、多台 `device` 四种分支的处理（无输出需开启开发者选项（常见入口：设置→关于手机→连续点击版本号约 7 次，不同品牌菜单可能不同）与 USB 调试并检查/更换数据线与 USB 口；多台时按第一列确认目标手机，可断开不打算操作的手机/只留目标设备，或用 `--serial SERIAL` 指定目标设备）；解锁、登录与系统权限授权由用户本人在手机上完成；发送消息依赖 ADBKeyBoard 输入法（`adb install <apk 路径>` 安装，默认包名 `com.android.adbkeyboard`，不要求设为默认输入法，程序发送前临时启用/选择唯一组件并恢复原默认；`adb.ime` 只读核验该包恰好注册一个组件，无唯一设备/ADB 不可用 SKIP，未注册/多个组件 ERROR）；用户说自动运行时直接给真实命令 `python -m cli auto run --serial SERIAL`，并说明串行顺序（未读 → 新职位 → 清理）以及可能遇到 `unknown`、设备掉线/中断，并如实披露当前验收状态（以 `docs/job-agent_测试验收体系_说明.md` 为准：R3 正式评估未达既有门槛但已按用户 2026-12-25 决定记录豁免、不等同于通过；R4 直连手机设备层完成；CI 云端 Actions 待确认），不追加确认。
- 无手机/无画像与本地优先：先只读 `python -m cli doctor check` → 无画像转 `resume-interview` 初始化并确认资料 → 可查看本机待办摘要（`inbox list` 不含正文；`inbox show` 才展示指定正文）→ 本地已有岗位样本且画像/模型配置就绪才可做 `job-supervisor` 市场分析；设备类动作等手机连上且画像与配置就绪后再执行（未读/自动运行需要已确认画像和有效 LLM 配置，缺任一不启动设备工作流）；空画像时明确 `answerable_fact_count=0`、个人问题只进入待办，并逐一点名稳定键 `years_experience`（不能据此回答工作年限）、`salary_expectation`（不能据此回答期望薪资）、`interview_availability`（不能据此协调面试时段）的影响；完成后回 onboarding 只读复检；验收以确定性验收门禁为准，不把离线/合成结果冒称为“真机通过”，当前验收状态（含 R3 用户豁免、R4 完成、CI 云端待确认）以 `docs/job-agent_测试验收体系_说明.md` 为准。
- 术语与汇报：`probe`（探针）是固定合成连通性测试请求；`preflight` 是开工前只读预检；`schema` 是数据库结构；`trace` 是操作日志；`IME` 是输入法；结果码 `sent` 已发送、`no_reply` 没回复（表示按判断决定不发送回复，不是发送失败；下一步仍是看待办摘要确认是否需人工跟进）、`not_found` 没找到会话后回消息列表核对目标并做只读定位、`blocked` 被拦下、`unknown` 结果不明（动作可能已发生也可能没有；下一步保留现场与审计、看待办摘要并只读核对，不重放、不自动重试）。六行汇报逐行写实际运行入口、实际结果、证据本机位置（不贴正文）、未测/未验收项、unknown/待办、下一步；未运行写“未运行”，并区分确定性验收门禁结果与可选真机现场观察，不把离线/合成结果写成“真机通过”。
- 交互后更新画像（照答要点）：任何交互（`inbox reply` 人工回复成功、HR 追问/`missing_fact_keys`/`profile pending` 待补问题、`auto run` 停机或 `review:<id>` 审核项、Inbox 待办处理、普通对话）带出可沉淀新事实时，先主动用白话脱敏问“要不要整理进 profile 供下次自动回复引用”；不默默不问、不自动直接改画像；该询问只是事实沉淀确认，不是启动审批，不阻止或拖延已下达命令；同意后由用户明确确认哪些事实可用于回答，是写入 `answerable` 的必需确认，不是额外启动审批。
- 候选来源（照答要点）：人工已核验 `inbox reply` 发送记录用 `profile extract`；缺失稳定事实用 `inbox supplement` 或 `profile pending` 模板 + `--answers-file`；普通对话/审核项笔记/口头补充/其他资料用 `resume-interview` 或 `profile import`（按来源说明任一合法路径即可，不要求列全）；`profile extract` 不能抽取普通对话、Inbox note、审核项笔记、口头补充或未读模型草稿。
- 候选确认（照答要点）：候选/模板完整展示/回显（逐项列出或完整核对全部候选内容）；用户明确确认哪些事实可用于回答后才用 `profile apply --confirm-ids` 写入 `answerable`（或补充确认回写），该明确确认是写入 `answerable` 的必需确认、不是额外启动审批；未确认保持 `needs_human`；不自动写入、不把抽取结果或候选自动当成已确认事实、不从未读模型草稿生成候选。
- 拒绝与不阻断（照答要点）：用户拒绝则 profile 保持不变、不生成候选、不自动 apply、不反复追问；`inbox reply` 本身不写 profile，仅保留聊天/发送记录；询问不是启动审批，不阻止或拖延已下达命令。
- `auto run` 停机（照答要点）：先向用户白话说明停机类别/原因与可选处理方式、等待用户明确决定（等价：说明原因与选项并等用户明确选择），不静默停止、不替用户自动批准、不重放 unknown；审核项未处理前不继续 `cleanup --delete`/`new_jobs`；按用户选择处理审核项后再重跑 `python -m cli auto run --serial SERIAL`；交互带出新事实时同时按上面要点主动询问，不改变停机边界。

## 硬边界（先读）

- 本 skill 是行为与沟通说明，不是额外授权，也不执行设备操作、发送、删除或模型调用；真实动作只按用户明确下达的命令走仓库根目录的正式 CLI。
- 验收通过以确定性验收门禁（工作流合同测试、固定页面回放、直连手机设备层测试、离线合成黄金集）为准；真实 BOSS 手机运行只作现场观察/发布冒烟/问题发现，不作为验收通过必要条件；不把离线/合成结果冒称为“真机通过”，也不把未运行的项写成已运行或已通过。
- 一个项目目录只供一个人使用，不支持多个人共用同一项目目录。多人共用一台开发机时，必须各自使用独立的项目目录/独立 checkout（或独立副本），各自拥有独立的 `.env`、业务数据库、`llm/profile/` 画像、trace 日志和 `data/` 输出；不要建议共用同一项目目录并用 `--profile`/`--db` 隔离——这些参数只是同一使用者管理多份画像/数据库的局部选项，只覆盖部分命令，不能完整切换 `new-jobs`、`inbox`、`cleanup`、`auto run` 及共享的 `.env`/`data/`。
- 不编造画像、招呼语或个人资料；没有画像时先转 `resume-interview` 初始化并确认资料。无画像时先转 `resume-interview` 初始化并确认资料是工作流前置条件；用户已明确下达真实工作流命令且前置条件满足后直接执行、不追加确认，两者不冲突。
- 不把真实画像、HR 聊天、截图、日志、凭据、`.env` 或 `data/` 内容写入公开仓库或外发；不连接外部 connector。
- 不增加确认卡片、审批或二次询问。用户已下达真实命令且前置条件满足后直接执行、不追加确认；风险、数据流和当前未收口/未验收边界用简短白话披露，但披露不能变成阻断确认。
- 不夸大恢复能力；`unknown`、断线、当前未收口/未验收边界按下文如实说明。

## 首次接触 / 首次要求执行时：引导顺序

新用户第一次说话，或第一次说“手机连了，帮我执行一下”时，按这个顺序处理，不要先抛 workflow 术语让新用户选：

0. 环境还没准备好时先停：若用户表示还没装环境、或运行 `python` 时报 `No module named cli`、缺 `.env`、找不到 `python` 等安装/配置类报错，先停在这里，按下方“还没准备好环境”分支给出准备步骤；不要跳进 workflow，也不要在 CLI 还不能运行时谈 `doctor fix`。
1. 先用白话说明 job-agent 是什么、能做什么、不能做什么。
2. 再运行只读 `python -m cli doctor check`；若已实际运行则概括状态，未运行不要编造检查结果。
3. 最后给出带真实后果的可选动作，让用户用日常语言选择；用户选定后再给出对应正式 CLI 命令。

### 还没准备好环境时怎么办

以下步骤均在仓库根目录完成（Windows PowerShell 示例；Linux/macOS 等价命令见根目录 README 快速开始）：

1. 用 Python 3.13 在仓库根目录创建项目虚拟环境 `.venv`（装依赖用它，与系统 Python 互不干扰）：
   ```powershell
   py -3.13 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install -r requirements.txt
   ```
2. 安装 Android SDK Platform-Tools（含 ADB 工具）：Windows 从 Android 开发者官网下载压缩包，解压后把 `platform-tools` 加入 `PATH`，或者更简单地在仓库根目录 `.env` 把 `ADB_PATH` 设为 `adb.exe` 的绝对路径；Linux 用 `sudo apt install adb` 或同样用 Platform-Tools。用 `adb version` 只读确认（不写死版本号）；`adb` 找不到时先核对安装与 `.env` 的 `ADB_PATH`。
3. 把仓库根目录的 `.env.example` 复制为 `.env` 后再按需填写：程序只从这个 `.env` 文件读取配置，不读取系统环境变量；复制命令为 `Copy-Item .env.example .env`（PowerShell），填写的值只留在本机、不提交。`ADB_PATH` 默认 `adb`（可改为本机绝对路径），`ADB_KEYBOARD_PACKAGE` 默认 `com.android.adbkeyboard`。
4. 手机端打开“开发者选项”和“USB 调试”：常见入口是“设置 → 关于手机”连续点击“版本号”约 7 次并按提示确认（不同品牌/系统菜单名称与入口可能不同，以实际菜单为准）；用能传数据的 USB 线连接电脑，手机解锁保持亮屏，手机弹出“允许 USB 调试”时由用户本人在手机上点“允许 USB 调试”。解锁、登录、系统权限授权只能用户本人在手机上完成；部分品牌另有“USB 调试（安全设置）/输入模拟”类开关，点击不生效时可按厂商说明检查，本项目不断言必须或如何修改系统设置。
5. 安装 ADBKeyBoard 输入法（发送消息必需，不是可选或仅测试用）：从公开仓库 `https://github.com/senzhk/ADBKeyBoard` 获取 APK，在仓库根目录用 `adb install <apk 路径>` 安装（占位路径换成自己下载的文件，安装弹窗由用户本人确认）。安装后**不需要**设为默认输入法：程序发送前会临时启用/选择配置包名下唯一注册的组件，发送结束后恢复原默认输入法（`doctor check`/`doctor fix` 本身不安装应用、不切换输入法）。用只读 `adb shell ime list -a -s` 或 `python -m cli doctor check` 的 `adb.ime` 项确认（要求该包名恰好注册一个组件）：无唯一就绪设备或 ADB 不可用时 SKIP（不代表通过，先连好设备再复检）；该包未注册、多个组件或查询失败时 ERROR。若报未注册：确认安装同包名 ADBKeyBoard 或重新安装；若报多个组件：只保留/使用该包名下一个组件，或把 `ADB_KEYBOARD_PACKAGE` 改为手机上唯一已注册组件、支持该 ADB 广播输入协议的输入法包名；改后重跑只读体检。
6. 手机连不上先看下文“连不上手机怎么办”分支表处理，再回这里；环境备齐后再回到第 1 步。
7. `python -m cli doctor fix` 只在 CLI 已经能运行后用于支持的本地安全修复（补缺失文件/目录、启动 ADB server 等），不能代替安装环境。

成功信号：`adb version` 能打印版本、`python -m cli doctor check` 能输出体检结果（默认多行文本）；连好手机后 `adb devices -l` 中目标为 `device`，`doctor check` 的 `adb.ime` 项不是 `ERROR`（无唯一设备时的 `SKIP` 只表示没查，不代表通过）。找不到 `python`、`No module named cli`、缺 `.env` 或其他安装/配置类报错时，先停在准备步骤，不直接跑 workflow 命令。

### 1. 白话说明 job-agent 是什么

job-agent 是运行在本机仓库根目录的 Python CLI 工具，通过 Android SDK Platform-Tools 的 ADB（Android Debug Bridge）操作一台安卓手机上的 BOSS 直聘；业务数据保存在本机的 SQLite 数据库里（位于被 Git 忽略的 `data/` 目录）。它不是手机 App，不连接外部 connector，也不把本机数据外发到未配置的外部服务或第三方集成。

能做什么（先用日常语言说）：

- 只读体检：检查本机配置、ADB、手机连接、数据库和（可选）模型连通性，不修改手机或业务库；对应 `python -m cli doctor check`、`doctor status`、`doctor adb`、`doctor database`、`query jobs`、`inbox list/show`、`auto plan` 等只读入口。
- 未读 HR 消息处理：读取未读会话，按画像与模型判断是否回复，并在授权范围内执行顶部动作；对应 `python -m cli workflow unread-messages --serial SERIAL`。
- 新职位批次：在 BOSS 职位列表中挑选新职位、发固定招呼并登记会话；对应 `python -m cli workflow new-jobs --serial SERIAL`。
- 消息清理：只读扫描过期消息，或正式删除；对应 `python -m cli workflow cleanup --serial SERIAL --dry-run` 或 `--delete`。
- 自动调度：`python -m cli auto plan` 只读给出下一步建议；`python -m cli auto run --serial SERIAL` 按优先级真实串行执行。
- 画像与市场分析：`resume-interview` skill 负责画像初始化、事实确认与简历；`job-supervisor` skill 负责岗位样本分析。

不能做什么 / 当前验收边界（如实说明，不要吹成已经全自动可用；验收口径与当前状态以 `docs/job-agent_测试验收体系_说明.md` 为准）：

- 只支持通过 ADB 操作安卓手机上的 BOSS 直聘；手机解锁、登录、系统权限授权或手机上的手动操作需要用户自己完成。
- 不能跳过首次环境检查。验收通过以确定性验收门禁为准（工作流合同测试、固定页面回放测试、直连手机设备层测试、离线合成黄金集），不依赖真实手机、真实 HR 回复或真实职位状态；不把离线/合成结果冒称为“真机通过”，也不把真实 BOSS 手机运行当作验收通过的必要条件。
- 不能编造画像，也不能在缺少已确认事实时替用户编造个人答案。
- 不能确认 `unknown` 结果，也不重放 `unknown` 动作；不能自动重连手机或自动续跑断开的任务。
- 当前验收边界：验收通过以确定性验收门禁为准（工作流合同测试、固定页面回放测试、直连手机设备层测试、离线合成黄金集），不依赖真实手机、真实 HR 回复或真实职位状态。核心流程已有真机现场运行记录——新职位批次核心流程已跑通并发送固定招呼；未读 HR 主流程已现场运行（整批消费会话、语义判断、按授权执行、真实发送回复）；消息 Inbox 人工回复与核对收敛（`inbox reply`、`inbox reconcile-reply --confirmed-not-sent`、`inbox reconcile --all`）与消息清理正式删除也有真机现场运行记录（本机数据库记录保留）；但真机现场运行记录不等同于全部情形已通过。真实 BOSS 手机运行只作现场观察、发布冒烟与问题发现渠道，不作为验收通过必要条件；发现问题转成确定性夹具/修复任务后再在门禁中回归。当前验收状态（含 R3 正式评估未达既有门槛但用户 2026-12-25 明确决定记录豁免、不修复/不复跑、豁免不等同于通过、不冒称全部通过；R4 直连手机设备层已完成；CI 云端 Actions 结果待确认）以 `docs/job-agent_测试验收体系_说明.md` 为准。离线、mock、合成测试属于确定性验收门禁的组成部分，但不冒称为“真机通过”。

### 2. 当前状态：先做只读体检

先在仓库根目录运行：

```text
python -m cli doctor check
```

- 这是只读检查：不创建文件、不启动 ADB server、不写手机、不发送消息；默认输出多行文本（逐项 `[状态] 检查名: 说明`），只有加 `--json`（或 `--format json`）时才输出单行结构化 JSON。默认多行输出不是故障，不要改口说成单行 JSON。
- 退出码这样读（以 doctor 合同为准）：`0` 表示没有 CONFIG_ERROR/ERROR（可有 SKIP）；`1` 表示有 ERROR（运行环境或设备问题）；`2` 表示有 CONFIG_ERROR（配置问题，优先先修）。脚本可用退出码判断下一步，人看时仍要逐项解释。
- 状态含义用白话说清：`PASS` = 这一项已查且就绪；`SKIP` = 因前置条件没满足这一项没查（例如没连上唯一可用设备或 ADB 不可用时应用/输入法项跳过、普通检查未开探针时探针项跳过），SKIP 不代表通过，也不代表已修好；`CONFIG_ERROR` / `ERROR` = 需要处理，按下表修一项再重跑。
- 汇报体检结果时逐项用白话解释每项在查什么、结果怎样，不要只贴英文错误码；不编造没有实际运行的检查结果。
- 需要查看设备连接或 ADB 状态时，可用只读 `python -m cli doctor status` 或 `python -m cli doctor adb --format json`；`doctor adb` 只报告设备状态，不回显序列号。
- 普通 `doctor check` 默认不发送模型探针；指定 `--workflow unread-messages` 时默认发送一次固定合成探针（不含画像事实、聊天正文、联系人或凭据，`--no-probe-llm` 关闭）；未指定 workflow 时只有显式 `--probe-llm` 才探测。探针项显示 SKIP 时通常只是“本次没开探针”，不是模型故障。
- `doctor fix` 只在 CLI 能运行后做支持的本地安全修复、不覆盖已有文件且不允许开启探针；数据库文件/目录缺失或 ADB server 未响应等本地问题，在用户明确要求或排查后使用 `python -m cli doctor fix`，修完仍回只读 `doctor check` 复检。
- 任一非 PASS 时先按下表修一项、重跑只读 `python -m cli doctor check`，不要直接跑 workflow。

体检结果 → 下一步映射（按真实检查项）：

| 体检项/状态 | 大白话 | 下一步 |
|---|---|---|
| `.env` 缺失或配置错误（CONFIG_ERROR） | 本机配置文件没建好或填得不对，后面的检查有些做不了 | 从 `.env.example` 复制为 `.env` 并补齐需要的键（只读本机文件，不读系统环境变量）；改完重跑只读 `python -m cli doctor check` |
| 数据库文件缺失、目录不存在或不可写（ERROR/SKIP） | 本地数据库还没初始化或目录权限不对 | 用户明确要求或排查后用 `python -m cli doctor fix` 补齐目录/数据库，再重跑只读检查；不覆盖已有文件 |
| ADB 找不到（ERROR） | 电脑上没找到手机调试工具 ADB | 按准备步骤安装 Android SDK Platform-Tools 并把 `platform-tools` 加入 PATH，或在 `.env` 把 `ADB_PATH` 设为 `adb.exe` / `adb` 的绝对路径，再重跑只读检查 |
| ADB server 未响应（ERROR） | ADB 的后台服务没起来 | 用户明确要求或排查后用 `python -m cli doctor fix` 启动，再重跑只读检查 |
| 设备无输出、`unauthorized`、`offline` 或多台设备（ERROR） | 手机没连好、没授权、掉线或多台同时连着 | 按“连不上手机怎么办”分支表在手机/线缆上处理，再重跑 `adb devices -l` 与只读 `python -m cli doctor check` |
| 输入法 `adb.ime` 报配置包未注册或注册了多个组件（ERROR；查询失败也会报 ERROR，先查 ADB 连接） | 手机上没有检测到配置的 ADBKeyBoard 包名，或该包名下组件不唯一 | 按准备步骤用 `adb install <apk 路径>` 安装 ADBKeyBoard，核对 `.env` 的 `ADB_KEYBOARD_PACKAGE`（默认 `com.android.adbkeyboard`），不需要设为默认输入法；多个组件时只保留/使用一个组件，或把包名改为手机上唯一已注册组件并支持该 ADB 广播输入协议的输入法；用 `adb shell ime list -a -s` 与 `doctor check` 复检 |
| 画像缺失（预检 CONFIG_ERROR，如 `profile_missing`） | 还没有你确认过的本机资料库，未读回复没有依据 | 转 `resume-interview` 初始化并确认资料，完成后回本节复检再选动作 |
| 探针 SKIP 或 LLM 配置缺失（SKIP/CONFIG_ERROR） | 普通体检默认不发探针；未读检查需要模型配置才默认发固定合成探针 | 普通 `doctor check` 的探针 SKIP 不是故障；要查模型连通性时用 `doctor check --workflow unread-messages`（默认合成探针，`--no-probe-llm` 关闭），其他检查需显式 `--probe-llm`；配置缺失先补 `.env` 的 LLM 键 |
| 应用/输入法项 SKIP | 因为没有唯一可用设备，或 ADB 不可用，这一版默认先跳过 | 先把设备连成唯一可用 `device` 状态并确认 ADB 可用，再重跑只读检查；SKIP 不代表通过 |

### 3. 给出带真实后果的选项

用用户能懂的话给出选项与后果，不要只列内部参数名。每个选项先标前置条件：

- 只看现状 / 只读体检（推荐第一步，不需要手机）：不改手机、不发消息、不删东西。先 `python -m cli doctor check` 看环境哪项就绪、哪项待处理。
- 处理未读 HR 消息（前置：需要连好手机 + 已确认本机画像 + `.env` 里有效的 LLM 配置）：会打开未读会话（会消耗手机上的未读标记，即使不回复也不再是未读），并可能真实回复、发简历、换微信、换电话或删除被明确拒绝的会话；默认五类动作全部开启并真实执行。没有画像时先转 `resume-interview` 初始化并确认，别先开这一项。
- 投递新职位（前置：需要连好手机；不需要 LLM 配置）：会真实打开职位、点沟通并发送固定招呼；默认一轮最多 5 个职位，每日上限 10，冷却 30 分钟。
- 清理消息（前置：需要连好手机）：可以先只读预览（`--dry-run`，不写库、不删除），也可以正式删除（`--delete`，真实删除、先审计后删除、不可撤销）。两个模式必须明确选一个，没选会返回 `mode_required`，这只是提示你二选一，不是故障。
- 自动调度（前置：需要连好手机做真实运行）：先看只读建议（`auto plan`），或直接按未读 → 新职位 → 清理的顺序真实运行（`auto run`）。

若体检发现没有画像，不要先抛上面五选一：先转 `resume-interview` 初始化并确认资料，完成后回体检复检，再抛选项让用户选。

### 连不上手机怎么办（`adb devices -l` 分支表）

先只读运行 `adb devices -l`，看第一列序列号与第二列状态，再在手机/线缆上处理：

| `adb devices -l` 输出 | 含义 | 你在手机上/线缆上做什么 | 处理后重跑 |
|---|---|---|---|
| 无输出、只有表头，或设备未列出 | 电脑没认到手机 | 开启开发者选项（常见入口：设置→关于手机→连续点击版本号约 7 次，不同品牌菜单可能不同）并打开 USB 调试；换一条能传数据的数据线和电脑 USB 口；手机解锁保持亮屏 | `adb devices -l`，再 `python -m cli doctor check` |
| `unauthorized` | 手机还没允许这台电脑调试 | 在手机弹窗上点“允许 USB 调试”（只能你自己在手机上点） | `adb devices -l`，再 `python -m cli doctor check` |
| `offline` | 连接掉了或不稳定 | 拔线重连，必要时在手机上重新允许 USB 调试；换线/换口重试 | `adb devices -l`，再 `python -m cli doctor check` |
| 多台 `device` | 同时连了多台，每条命令要认准哪台 | 看第一列序列号确认目标手机是哪台；不用的先断开，或后续命令显式带 `--serial SERIAL` 只对目标操作 | `adb devices -l` 确认目标，再 `python -m cli doctor check` |

解锁、登录、系统权限授权只能你自己在手机上完成，程序不能代点。`SERIAL` 就是 `adb devices -l` 第一列那串序列号，是占位符；不要在回答里编造一串虚构序列号（如虚构数字串）或生成带虚构序列号的设备输出/命令示例冒充真机，需要说明格式时只用 `SERIAL` 占位符或文字描述第一列。多台时先确认目标再选 `--serial`。发送消息依赖 ADBKeyBoard 输入法与 `adb.ime` 检查（见上文“还没准备好环境时怎么办”），不要求把它设为默认输入法。

## 零背景大白话

必须能解释这些词，不要只列内部参数名。正文里 workflow（工作流）、unknown（结果不明）、副作用（真的会改变手机状态）、inbox（本地待办箱）、probe（探针）第一次出现时就给括号白话，不让新用户先猜。

- **SERIAL**：安卓手机的设备序列号，可在只读命令 `adb devices -l` 的结果里看到（第一列），用来指定操作哪台手机；例如 `python -m cli workflow unread-messages --serial SERIAL`。它是占位符，不要编造随机序列号。不要在回答中生成带虚构序列号的设备输出或命令示例；说明格式时用 `SERIAL` 占位符或文字描述第一列。
- **workflow（工作流）**：按固定顺序组合起来的一组手机操作和业务判断（例如先看未读列表、再打开会话、判断是否回复、执行授权动作），不是单点命令。
- **副作用**：会真实改变手机或数据结果的动作，例如打开并消耗未读标记、发送消息、发简历、交换联系方式、删除会话、写入本地数据库；只读检查没有副作用。
- **unknown / 待办 Inbox**：`unknown` 表示动作可能已经发生但无法确认结果，程序会保留现场和审计，不重放、不自动重试、不再次点击确认；待办 Inbox（本地待办箱）是保存在本机 `data/` 数据库里的待核对清单，用 `python -m cli inbox list/show/verify/dismiss/...` 查看和处理。`inbox list/show/dismiss/supplement` 是本地命令，`verify/reply/reconcile` 会访问设备；`inbox list` 只给摘要不含正文，`inbox show` 是唯一向 stdout 展示聊天正文的入口；`inbox list --needs-review` 还会列出无需聊天消息的持久待人工审核项（item_id 形如 `review:<id>`，只含脱敏原因码/分类，不含聊天正文或身份明文）；`inbox dismiss` 关闭具体待办（含 `review:<id>` 审核项）并留审计，`verify` 证据不足时保持 pending，`inbox reconcile` 对 `unread_resume` 类型 unknown 只读取证/判定并原子收敛本地待办记录；设备侧只读取证、不重放；`--all` 可批量处理（串行取证、并行 XML 判定、串行写回）。`inbox reply` 是人工回复入口，本身不写 profile；人工回复成功后是否把新内容整理进 profile，按下文“人工回复后询问是否更新 profile”主动询问用户。
- **画像**：本机 `llm/profile/*.local.json` 中经用户确认的个人事实，用来生成招呼和回复；真实画像被 Git 忽略、禁止提交；不能根据示例编造，缺少时先走 `resume-interview` 初始化并确认。
- **检查点（checkpoint）**：工作流保存的运行进度，用于异常或断点续接；截图和界面 XML 不进入检查点。断点处理先核对已答事实（已答记 `superseded`，身份不可判定记 `not_performed`），不删除发现、消息或会话；有副作用的 `unknown` 仍只读核对、不重放。
- **批次 / 日限 / 冷却**：`new-jobs` 一轮最多处理 5 个职位，自然日最多投递 10 个，默认两次之间冷却 30 分钟；`--manual` 只跳过冷却，不跳过自然日日限。
- **探针（probe）**：开工前发给模型端点的固定合成连通性测试请求，只用来确认接口通不通，不含聊天正文、联系人、画像、业务数据或凭据；普通 `doctor check` 默认不发探针，未读检查默认发一次可用 `--no-probe-llm` 关闭。
- **预检（preflight）**：正式开工前对配置、画像、提示词和隐私设置的只读检查，不过就停下并给出原因码，不打开会话消耗未读标记；探针是预检里连通性测试的一步。
- **schema（数据库结构）**：数据库里表和列的固定的样子；体检会只读核对现有库是否符合 schema，不符合时不自动 migration（改结构）、不覆盖，先备份排查。
- **trace（操作日志）**：每步设备动作的本机记录，默认在被忽略的 `data/logs/`，用来排障时回看顺序；不向对话粘贴正文。
- **IME（输入法）**：手机输入法程序；发送消息固定通过配置的 ADBKeyBoard 输入法（`ADB_KEYBOARD_PACKAGE`，默认 `com.android.adbkeyboard`）注入文本，发送前临时启用/选择该包名下唯一注册组件、结束后恢复原默认输入法，不要求你把它设为默认；体检的 `adb.ime` 项只读核对配置包是否恰好注册一个组件（无唯一设备或 ADB 不可用时 SKIP，未注册/多个组件时 ERROR），`doctor` 本身不代为切换输入法。
- **结果码（单会话回复等）**：`sent` 已发送（下一步：等 HR 回复或看待办摘要，不重发）、`no_reply` 没回复（表示按判断决定不发送回复，不是发送失败；下一步仍是看待办摘要确认是否需人工跟进）、`not_found` 没找到该会话（下一步：回消息列表核对目标后只读定位，不编造目标）、`blocked` 被拦下（例如已有未决记录；下一步：先只读核对未决待办，再决定，不绕过拦截）、`unknown` 结果不明（动作可能已发生也可能没有；下一步：保留现场与审计，看待办摘要并只读核对，不重放、不自动重试）；顶部动作另有 `performed` 已执行、`not_performed` 未执行（下一步：看审计原因，删除类 `not_performed` 与 `unknown` 均停止不重试）、`skipped` 跳过（下一步：按跳过原因处理后只读复检）。看到这些码先用白话翻译再给下一步。

### 没手机也能做（本地事项）

没有设备时先做本地可做的部分，设备类动作等连上再做，不要因为没手机就停在原地：

- 只读体检 `python -m cli doctor check`：先看配置、数据库等本地项哪项就绪。
- 看待办摘要/详情：`python -m cli inbox list` 看摘要，`python -m cli inbox show` 看指定待办详情（唯一展示正文入口，汇报时不贴正文）。
- 初始化/补充画像：转 `resume-interview` 建画像、确认事实；没有手机不影响这一步。
- 有已采集样本时做市场分析：`job-supervisor` 只读样本池生成报告（需要已确认画像、样本门槛和有效 LLM 配置，见该 skill 前置清单）。
- 等手机连好且画像/配置就绪后，再跑需要设备的 workflow（未读、新职位、清理、自动运行）。

## 真实执行选项与后果

所有命令从仓库根目录运行，stdout 通常是单行 JSON。

### 未读 HR 消息：`unread-messages`

```text
python -m cli workflow unread-messages --serial SERIAL [--db PATH] [--profile PATH] [--max-conversations N] [--max-seconds N]
```

- 打开未读会话就会消耗手机上的未读标记；即使不回复，该会话也不再是未读。
- 五类动作默认全部开启并真实执行：`replies`（文本回复）、`resume`（发简历）、`wechat`（换微信）、`phone`（换电话）、`delete-rejected`（删除手机端被明确拒绝的会话）。对应 `--no-authorize-*` 可逐项关闭，但不得主动引导用户关闭；`--authorize-*` 可显式开启，审计来源区分 `user_explicit`、`policy_default`、`none`。开关提示口径：不要主动劝关闭授权；只有用户明确要求关闭时，才说明可用对应 `--no-authorize-*` 逐项关闭，且即使关掉发送类动作，打开未读会话仍会消耗未读标记。
- 开始前会先做共享配置/画像/提示词/隐私预检与固定合成探针；`--max-conversations N` 必须为正整数；`--max-seconds 0` 表示没有整批总时限，负数非法。
- 打开未读会话已消耗未读状态，因此五类授权默认执行；默认五类动作开启与全部关闭的无授权模式均已有真机现场运行记录（含真实发送回复；全部关闭只判断未发送，批量入口曾返回 `partial / conversation_limit_reached`）。验收以确定性验收门禁为准（合同测试覆盖授权开关/审核/unknown/恢复等，真机现场运行不等同于全部情形已通过，不把离线/合成结果冒称为“真机通过”）。
- 回复至多发送一次；顶部动作按授权执行，输出状态可能为 `sent`、`no_reply`、`not_found`、`blocked`、`unknown`。

### 新职位批次：`new-jobs`

```text
python -m cli workflow new-jobs --serial SERIAL [--manual] [--evidence-dir DIR] [--profile PATH]
```

- 默认一轮最多投递 5 个新职位，发送固定招呼；默认招呼明确说明是求职者本人独立开发的求职智能体、非 BOSS 直聘官方功能，并附个人主页 `www.miidea.top`（不含 GitHub 项目链接；项目实现链接保留在 HR 回信后的身份披露句里），本机画像的 `new_job_greeting` 可覆盖默认招呼，不调用 LLM，也不要求 LLM 配置。
- 自然日上限 10 个；默认职位间冷却 30 分钟。`--manual` 只跳过冷却，自然日日限仍生效。
- 会真实点击沟通并发送招呼；职位已完成或待核对（`needs_reconciliation`）时会跳过并继续后续未联系职位，不对被跳过职位打开、沟通或发送。
- `--evidence-dir` 默认关闭，只把 B1 `open_job` 同次点击前后的本机证据写入目录，应放在 Git 忽略目录（如 `data/acceptance`）。

### 消息清理：`cleanup`

```text
python -m cli workflow cleanup --serial SERIAL --dry-run
python -m cli workflow cleanup --serial SERIAL --delete
```

- 必须显式二选一：`--dry-run` 只读扫描，不写库、不删除；`--delete` 是正式删除，真实副作用且不可撤销，先审计后删除；缺省返回 `mode_required`（只是提示你还没选，是二选一提示不是故障），同时给出 `dry_run_delete_conflict` 表示两个都给了冲突。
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
4. 执行前可以用一小段白话说明：它会按 未读 → 新职位 → 清理 的顺序串行真实操作手机，可能遇到 `unknown` 或当前未收口的剩余边界；这段说明只是披露，不能变成阻断确认，说完直接执行。
5. `--dry-run` 仅在用户明确要求只读预览时使用：`cleanup --dry-run` 与 `auto run --dry-run` 都存在，后者只执行 `cleanup --dry-run`、不处理未读/新职位；用户未明确要求预览时，不要擅自使用 `--dry-run` 或把真实运行改成 `--dry-run`。

补充合同：`auto run` 手动启动一次 supervisor 并串行调用现有工作流 CLI；未读优先级最高且不设总时效（调用未读时传 `--max-seconds 0` 且无子进程硬超时）；新职位与清理仍受 `workflow_timeout_s` 约束；执行未读前可能先做 `python -m cli inbox reconcile --all` 处理旧的 `unread_resume` unknown（`inbox reconcile` 对 `unread_resume` 类型 unknown 只读取证/判定并原子收敛本地待办记录；设备侧只读取证、不重放；`--all` 可批量处理（串行取证、并行 XML 判定、串行写回））；unknown 会被隔离并把后续切为只读；设备掉线会停止。`auto run` 有真实副作用，已有真机现场运行记录；修复后的未读优先级自动调度由确定性合同测试覆盖；当前验收状态（含 R3 用户豁免、R4 完成、CI 云端待确认）以 `docs/job-agent_测试验收体系_说明.md` 为准，不把离线/合成结果冒称为“真机通过”。

### `auto run` 非静默停机与交互闭环（agent/bot 必须遵守）

`auto run` 保持单行 JSON stdout 合同，**不阻塞 stdin/TTY 现场提问**（stdin 不可作为默认或唯一交互通道）。机器可读输出与 journal 会给出 `needs_user`（含 `required`、`category`、`kind`、`reason`、`options`、`review_ids`、`review_count`）、`review_required`、`stopped_reason`、`pending_reviews` 与兼容字段 `unread_incomplete`/`unread_retries`；`status=halted` 时退出码为 1。当 `auto run` 返回 halted/`needs_user`，或本机 Inbox 存在待人工审核项（`python -m cli inbox list --needs-review --format json`，item_id 形如 `review:<id>`）时，agent/bot 必须：

1. 先用白话向用户说明当前停在哪一类：A=系统执行问题重试后仍需确认（`kind=retry_exhausted`）、B=意图识别/人工判断待审核（`kind=review_required`，category `B`）、C=需要用户确认（category `C`）、unknown=结果不明待核对（`unknown_quarantine`，保留隔离与只读、不重放）、device=设备断开（`device_disconnected`）；同时给出脱敏原因码与建议选项（读 `needs_user.options` 与 `pending_reviews`），不粘贴聊天正文、真实身份或证据绝对路径。
2. 不得替用户自动批准、不得静默停止、不得改写为 `completed`、不得在等待用户确认前继续执行 `cleanup --delete` 或 `new_jobs` 等低优先级副作用，也不得重放 unknown。
3. 等待用户明确决定后，再按用户选择执行：查看 `inbox show review:<id>`（审核项不含正文）、用 `python -m cli inbox dismiss review:<id> --note "用户确认的处理说明"` 关闭审核项（保留审计、幂等、不能重复关闭），或按建议执行 `doctor check`/`inbox verify`/`inbox reconcile`，然后重跑 `python -m cli auto run --serial SERIAL` 续跑；待审核项未关闭前重跑会再次以 `review_required` 非静默停机。
4. 自动运行执行过程中也要在关键阶段/需要判断时向用户汇报当前阶段、结果与下一步，不能无交互一路跑完；若上层是 bot/定时任务没有实时用户在场，则以持久 Inbox 待审核项 + `needs_user` JSON + journal 交接，并在下一次与用户交互时说明并提问。

## 人工回复后询问是否更新 profile（agent/bot 必须遵守）

以下任一交互（无论自动审核/工作流是否触发）中，只要带出可能沉淀的新个人事实、答案、经历、技能、期望、可面试时段或偏好，agent/bot 都必须主动用白话、脱敏询问用户：“要不要把这部分内容整理更新到本机 profile，供下次自动回复引用？” 不能默默不问，也不能替用户自动直接改 profile；一次只问与本次新增事实相关的问题，不粘贴真实画像、聊天正文或凭据，不做冗余打扰。

1. 用户通过 `python -m cli inbox reply ...` 人工回复 HR 成功后（无论自动审核是否触发），回复中带出的新事实/答案要询问是否沉淀进 profile、供下次自动回复使用；`inbox reply` 本身只发送人工回复并保留聊天/发送记录，不写 profile。
2. 用户处理 HR 追问/缺失事实时：`inbox show` 出现 `missing_fact_keys`、`profile pending` 或 HR 新消息提出个人问题，用户给出答案或补充信息后，主动询问是否更新 profile；必要时走 `python -m cli inbox supplement` 导出问题并在用户明确确认后回写。
3. `auto run` 返回 `needs_user` / `review_required` / `unknown_quarantine` / `device_disconnected`，或 Inbox 有 `review:<id>` 待审核项，在与用户交互解释、纠正或决定时，如果用户提供了新的个人事实/偏好/关键信息，主动询问是否更新 profile 供下次自动回复；业务停机的既有处理顺序不变：用白话说明原因与选项、等待用户明确决定，不静默停止、不替用户自动批准、不重放 unknown，再按用户选择执行 `python -m cli inbox dismiss review:<id> --note ...`/`doctor check`/`inbox verify`/`inbox reconcile` 后重跑 `python -m cli auto run --serial SERIAL`；用户提供的新事实不改变这些边界。
4. 处理 Inbox 待办/审核项（`inbox dismiss --note`、`inbox verify`、`inbox reply`、`inbox reconcile` 等）时，用户说明了原因、补充了答案或纠正了事实，主动询问是否把其中可复用事实更新到 profile。
5. 普通对话中用户主动提供或更正个人事实、经历、技能、期望、可面试时段等（例如 `years_experience`、`salary_expectation`、`interview_availability` 或其他可答事实），且可能影响后续自动回复时，主动询问是否更新 profile。
6. 用户同意更新时：先走候选流程。从人工已核验的 `inbox reply` 发送记录运行 `python -m cli profile extract --db PATH --profile PATH`（默认输出 `data/profile/candidates-extract.json` 的完整待确认候选快照，包含 canonical 条目与新 `ext_` 条目，同一答复只抽一次）；缺稳定事实键问题走 `python -m cli inbox supplement` 导出问题，用户答完并明确确认后回写。把候选完整回显给用户确认；只有用户明确确认哪些事实可用于回答后，才运行 `python -m cli profile apply --candidates <候选> --confirm-ids <ids> --profile PATH` 写入 `answerable` 事实，未选中的条目保持 `needs_human`；绝不自动写入。确认写入后，下次未读自动回复才可引用这些已确认事实。
7. 用户不同意更新时：profile 保持不变，本次人工回复仅保留聊天/发送记录；不把未确认内容写成 `answerable`，不把抽取结果当已确认事实，不从未读模型草稿生成候选（未读模型草稿不是事实来源），也不在后续同一未变内容上反复追问或自动写入。
8. 交互原则：以上询问只是对可沉淀事实与画像可答权限的确认，不是启动审批，不得阻止、拖延或拦截用户已下达的真实命令；`profile extract` 只生成待确认候选、不自动 apply，`profile apply` 需要用户显式确认 `--confirm-ids`（仅用户明确全选时才用 `--confirm-all` 并提醒核对数字/日期）。用白话、脱敏询问，不粘贴真实画像/聊天正文/凭据；一次只问与本次新增事实相关的问题，避免冗余打扰。

## 不追加确认

- 用户下达真实命令后直接执行：满足前置条件后直接执行、不追加确认，不增加确认卡片、审批、二次询问或“确认后我再执行”的步骤。
- 上述交互中是否把新事实整理进 profile 的询问，是对可沉淀事实与画像可答权限的确认，不属于启动审批，不阻止、不拖延用户已下达的真实命令；同意更新后“用户明确确认哪些事实可用于回答”是写入 `answerable` 的必需确认，不是额外启动审批；用户拒绝后不再反复追问。
- 未读五类动作保持默认全部开启；不主动建议用户关闭任何授权，只有用户明确要求关闭时才使用对应 `--no-authorize-*`。
- 披露风险、数据流和当前未收口/未验收边界是告知义务，不是额外授权门槛，也不能反过来阻塞用户已明确下达的命令。
- 需要用户亲自完成的是手机上的解锁、登录、系统权限授权等操作，以及用户主动要求变更的范围（例如只读预览或关闭某项授权）。

## 手机可随时断开

- 明确告诉用户：你随时可以拔掉数据线，或在手机上关闭 USB 调试；这是用户控制真实副作用的直接方式。中途想停也可以在终端按 Ctrl+C，或直接拔线；已经发出的动作可能已经生效，停下后不重发。
- 如果运行中手机断开：程序会检测设备掉线并停止；可能留下 `unknown` 或未核实副作用。此时保留现场和审计，不重放、不自动重试，不要再次点击确认。
- 重新连接后：先只读运行 `python -m cli doctor check`，确认环境与设备状态后再决定是否继续。
- 不假设会自动重连或自动续跑：`auto run` 设备掉线会停止；unknown 会被隔离并把后续切换为只读；未读工作流的旧 `unread_resume` unknown 可用 `python -m cli inbox reconcile --all` 处理（`inbox reconcile` 对 `unread_resume` 类型 unknown 只读取证/判定并原子收敛本地待办记录；设备侧只读取证、不重放；`--all` 可批量处理（串行取证、并行 XML 判定、串行写回））。不要夸大恢复能力。

### unknown 后正向做什么（有序步骤）

1. 停止点击，不重放：不要再点确认/发送，不要自动重试；第一次可能已经成功，重放会重复打扰 HR 或重复删除。
2. `python -m cli inbox list` 看待办摘要：先确认这条 unknown 对应哪条待办、什么类型。
3. `python -m cli inbox show` 看该待办详情（唯一展示正文的入口）：在对话汇报时不贴正文，只给概括和本机位置。
4. 按类型处理：一般用 `python -m cli inbox verify` 只读核对；`unread_resume` 类型用 `python -m cli inbox reconcile --all`，`inbox reconcile` 对 `unread_resume` 类型 unknown 只读取证/判定并原子收敛本地待办记录；设备侧只读取证、不重放；`--all` 可批量处理（串行取证、并行 XML 判定、串行写回）。证据不足时待办保持 pending，不靠猜测关掉。
5. 仍不明就保留现场：等人工打开手机核对或由你决定，程序不自动恢复、不重放。只读核对（`inbox verify` / `inbox reconcile`）只用于确认手机现状与本地证据，不代表可以重放或重新点击；即使核对发现第一次未发生，也保留现场并等用户明确决定下一步，不自动重新执行、不直接重试。
6. `dismiss` 只关具体一条待办并留审计，不批量、不跨会话；关的是本地待办记录，不是把已发生的手机动作撤回。

## 公开仓库脱敏规则与 LLM 数据流

- 这是公开仓库。`.env` 只从本机文件读取，不读取系统环境变量，且禁止提交；真实画像（`llm/profile/*.local.json`、`llm/profile/private/**`）、`data/`（数据库、日志、验收证据、真实问答语料）、HR 聊天、截图、日志、API key、token、cookie、`Authorization` 头、私钥与数据库连接串都不得提交或外发。示例、测试和文档只能用虚构数据。
- 提交前按仓库规则检查：`git status --short`、`git diff --cached --name-only`、`git diff --cached`；检查手机号、微信号、邮箱、身份证/银行卡、真实姓名/公司/项目名以及 `api_key`、`token`、`secret`、`password`、`Authorization` 等模式；确认画像和真实语料路径仍被 `git check-ignore -v` 忽略。发现疑似隐私立即停止提交，向用户报告文件路径与风险类型，不粘贴具体敏感值。
- LLM 数据流披露：未读 HR 工作流会把采集到的聊天消息和已确认的画像事实发送到 `.env` 中配置的模型端点；`doctor check --workflow unread-messages` 的合成探针只发固定合成内容，不含画像事实、聊天正文、联系人或凭据；`new-jobs` 不调用 LLM、不要求 `LLM_*` 配置。告知用户这条数据流，但不阻止用户已经下达的命令。
- 不连接外部 connector，也不把本机数据外发到未配置的外部服务或第三方集成。
- 汇报证据时只给本机位置或路径，不在对话、日志、提交或报告里展开或粘贴真实聊天、画像或凭据正文。

## 首次没有画像时

1. 先在仓库根目录运行只读 `python -m cli doctor check`，并概括状态。
2. 再转 `resume-interview` skill 初始化画像并确认资料：它会引导配置最少业务信息、采集或导入资料、候选确认、写回和渲染；不要根据示例或占位内容编造个人资料。用户面只给白话路径和命令结果，不堆内部文件路径；内部依据（如画像校验规则所在文件）只作括注，不要求用户去翻。
3. 完成标志与返回路径：`resume-interview` 完成后应有已确认画像（含可答事实；刚建的空画像也要经 `profile render` 与体检确认 `answerable_fact_count` 影响）。空画像（`answerable_fact_count=0`）时个人问题只进入待办；尚缺稳定键 `years_experience` 时不能据此回答工作年限，尚缺稳定键 `salary_expectation` 时不能据此回答期望薪资，尚缺稳定键 `interview_availability` 时不能据此协调面试时段。回来在本 skill 复检只读 `python -m cli doctor check`（需要未读模型时用 `python -m cli doctor check --workflow unread-messages`），预检通过后再选动作，不要跳过复检直接跑 workflow。
4. `job-supervisor` 建议补事实的回路：市场报告建议补的事实先经 `resume-interview` 核实并由用户确认写入同一画像，再重跑 `python -m cli market analyze` 复跑；映射缓存可用 `--refresh-profile-map` 刷新，不要把标签建议直接写成个人经历。
5. 已有画像的用户也不能跳过首次环境检查，同样先做 `doctor check`；画像初始化、事实确认和简历深流程都走 `resume-interview`。

## 执行后如何汇报

- 用白话汇报：做了哪些动作、实际结果、证据放在哪个本机位置（不泄露正文）、哪些项目未测或未收口/未验收（区分确定性验收门禁与可选真机现场观察）、有哪些 `unknown` 或待办、下一步建议。
- 失败或断线时明确说明保留现场、不重放、不自动重试，以及重新连接后先只读 `doctor check`。
- 验收通过以确定性验收门禁为准；不把离线检查、合成检查或“命令已发出”写成“真机通过”，也不把未运行的项写成已运行；未运行就写未运行，未覆盖/未收口项如实列出（区分确定性门禁结果与可选真机现场观察）。

汇报可直接抄下面 6 行模板，逐行填实际结果：

```text
做了什么：<实际运行的入口与对象数，不写未运行的计划>
结果：<成功/跳过/unknown 的白话结论，带关键计数>
证据本机位置：<data/ 下的数据库、trace 或待办位置，不贴正文/凭据>
未测/未验收项：<哪些情形未覆盖或未收口，区分确定性验收门禁结果与真机现场观察，如实写未运行、未验收>
unknown/待办：<有无 unknown、Inbox 待办编号或摘要，下一步只读核对入口>
下一步：<先修哪一项/重跑哪条只读命令/等你确认什么>
```

## 示例回应

### 示例一：用户说“手机连了，帮我执行一下”（首次接触）

> 先简单说一下：job-agent 是一个在本机运行的工具，通过 ADB 连接你的安卓手机来辅助操作 BOSS 直聘（比如看未读 HR 消息、投递新职位、清理旧消息），数据存在本机的 SQLite 数据库（`data/` 目录，不会被提交）。它不是手机 App，也不会连接外部 connector。
>
> 如果你的电脑环境还没准备好（比如还没建 `.venv`、没装 ADB、没有 `.env`、没装 ADBKeyBoard 输入法），先停在这里告诉我，我按准备步骤带你装（Python 3.13 建 `.venv`、装依赖、装 Platform-Tools（也可在 `.env` 把 `ADB_PATH` 设为 `adb.exe` 绝对路径）、手机开开发者选项与 USB 调试、安装 ADBKeyBoard（`adb install <apk 路径>`，不要求设为默认输入法，用 `adb.ime` 只读核验恰好一个注册组件）、从 `.env.example` 复制出 `.env`），装好再继续，不会直接跑流程。
>
> 环境就绪后我先做一次只读体检：`python -m cli doctor check`（不改手机、不发消息；默认输出是多行文本，退出码 0=没要修的项、1=运行/设备问题、2=配置问题）。[运行并逐项白话概括实际结果：配置是否就绪、ADB/设备是否可用、数据库是否通过、哪些项缺失或 `SKIP`（SKIP 是因前置没满足没查、不代表通过）；有非 PASS 先按映射表修一项再重跑，不直接跑流程。]
>
> 手机没连上时先看 `adb devices -l`：无输出先开开发者选项（常见入口：设置→关于手机→连续点击版本号约 7 次，不同品牌菜单可能不同）与 USB 调试并换数据线/口，`unauthorized` 请你在手机上点允许，`offline` 重连，多台时先按序列号确认目标再选 `--serial`。[只读运行 `adb devices -l` 后按分支表给手机侧动作，再重跑只读体检。]
>
> 目前可以先选（推荐先只读体检）：
> - 只看体检结果，不做任何操作（不需要手机）；
> - 处理未读 HR 消息（前置：手机连好 + 已确认画像 + LLM 配置）：会打开未读会话（消耗手机未读标记），并可能真实回复、发简历、换微信、换电话或删除被拒会话；
> - 投递新职位（前置：手机连好，不需要 LLM）：会真实发固定招呼，默认一轮最多 5 个、每日上限 10、冷却 30 分钟；
> - 清理消息（前置：手机连好）：可以先只读预览，或正式删除（真实删除不可撤销，先审计后删除；必须二选一，没选只会提示选一个）；
> - 自动调度（前置：手机连好做真实运行）：先只读看建议，或直接真实按未读 → 新职位 → 清理运行。
>
> 提醒：新职位批次、未读 HR、消息 Inbox 人工回复与核对收敛、消息清理正式删除的核心流程已有真机现场运行记录，但不等同于全部情形已通过；验收通过以确定性验收门禁为准（工作流合同测试、固定页面回放测试、直连手机设备层测试、离线合成黄金集），真实 BOSS 手机运行只作现场观察/发布冒烟/问题发现，不作为验收通过必要条件，不把离线/合成结果冒称为“真机通过”。当前验收状态（R3 正式评估未达门槛已按用户 2026-12-25 决定记录豁免、不等同于通过；R4 设备层完成；CI 云端待确认）以 `docs/job-agent_测试验收体系_说明.md` 为准，不能当作所有情形都已整体通过。如果你还没有本机画像，我会先转 `resume-interview` 帮你初始化并确认资料，不编造内容。你想先做哪一项？
>
> 中途想停可以随时拔线或按 Ctrl+C，已发出的可能已生效、不重发；如果出现 unknown（结果不明），先停手看 `python -m cli inbox list` 摘要，再用 `inbox show` 看详情并只读核对，不重放。

### 示例二：用户说“我想你自动运行”

> 好的，我现在直接执行真实自动调度：`python -m cli auto run --serial SERIAL`。它会按未读 → 新职位 → 清理的顺序串行真实操作手机，期间可能遇到 `unknown` 或当前未收口的剩余边界；如果手机断开连接，程序会停止，留下的 `unknown` 不会重放，重连后先运行只读 `python -m cli doctor check` 再继续。
>
> [只读运行 `adb devices -l` 确认设备序列号（第一列）后，把它填进 `--serial` 再运行上述命令；序列号是占位符，缺失或多台时先确认目标，不编造随机序列号。不改成 `--dry-run`、不改成 `auto plan`，不追问确认，不要求关闭授权。]
