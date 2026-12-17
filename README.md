<p align="center">
  <strong>job-agent</strong>
</p>
<h3 align="center">用 Android ADB 辅助个人求职者处理 BOSS 直聘职位与 HR 会话。</h3>

<p align="center">
  <img src="docs/assets/readme/hero.webp" alt="job-agent：Android 设备、HR 会话与自动化流程示意" width="880" />
</p>

job-agent 将设备操作、业务动作和工作流组合成可审计的命令行工具，面向需要在本机辅助求职投递的个人求职者。
运行时使用 Python 标准库、Pydantic v2、SQLite、LangGraph 和 Android SDK Platform-Tools。
新职位批次有有限实机尝试；未读、Inbox、清理等流程仍按各自范围验收，不能把离线检查当作整体实机通过。

<p align="center">
  <a href="#快速开始">快速开始</a> ·
  <a href="#当前能力">当前能力</a> ·
  <a href="#消息-inbox">消息 Inbox</a> ·
  <a href="#岗位市场分析">岗位市场分析</a> ·
  <a href="#环境检查与测试">环境检查与测试</a> ·
  <a href="#回放语料库离线回归">回放语料库</a> ·
  <a href="#项目文档">项目文档</a> ·
  <a href="#边界与限制">边界与限制</a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.13-3776AB" alt="Python 3.13" />
  <img src="https://img.shields.io/badge/Android-ADB-3DDC84" alt="Android ADB" />
  <img src="https://img.shields.io/badge/SQLite-7%20tables-003B57" alt="SQLite 七表" />
  <img src="https://img.shields.io/badge/tests-unittest-555555" alt="Python unittest" />
  <img src="https://img.shields.io/badge/status-not%20fully%20accepted-red" alt="整体工作流未通过实机验收" />
</p>

> **当前状态**
>
> 新职位批次只有有限实机尝试，整体工作流尚未通过实机验收；未读 HR、Inbox、清理和自动 supervisor 仍有各自未验收范围。
> 2026-12-15 至 12-17 的离线更新包括：`auto run` 未读前只读 reconcile 旧 unknown，未读任务无总时效；无可判断入站的采集记为 `needs_review` 后返回列表继续扫描；清理连续性遍历改用保留相邻视口重叠的小步滚动；Job Supervisor 市场 HTML 默认由程序模板生成。
> 新职位批次离线实现了预算余量停止、明确关闭职位跳过，以及按已核实失败输入哈希安全替换遗留自动草稿；这些改动均未据此宣称实机通过。清理实际滚动量也尚未实机校准。
> 数据库当前 schema 为七表、一视图。历史授权来源由可解释字段启发式回填，不能证明命令行显式开关来源；近期工作未访问或迁移 `data/` 下的真实业务库。

## 快速开始

这节说明如何准备 Python 环境、连接 Android 设备并运行首个工作流。

### 1. 安装运行依赖

在 Windows PowerShell 的仓库根目录运行：

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
python -m cli doctor check
adb devices -l
```

确认目标设备在 `adb devices -l` 中显示为 `device`。查看工作流命令帮助：

```powershell
python -m cli workflow --help
```

### 2. 执行新职位批次

```powershell
python -m cli workflow new-jobs --serial SERIAL
```

将 `SERIAL` 替换为设备序列号。此命令会操作真实 BOSS 应用，可能发起沟通并发送固定招呼。加 `--manual` 仅跳过冷却，每种模式仍遵守自然日日限：

```powershell
python -m cli workflow new-jobs --serial SERIAL --manual
```

<details>
<summary>配置、默认批次参数与固定招呼</summary>

程序只读取仓库根目录的 `.env`，不读取系统环境变量。数据库和 trace 默认分别写入 `data/job_agent.sqlite3` 与 `data/logs/`。

运行环境需要 Python 3.13、Android SDK Platform-Tools（提供 `adb`）及已启用并授权 ADB 调试的 Android 设备。项目依赖 Python 标准库、Pydantic v2、同步 LangGraph（含 SQLite checkpointer）和 Pillow；`requirements.txt` 固定了在本机 Python 3.13 验证过的图运行时版本，ADB 单独安装。

图运行时为每个业务库写入同名检查点文件（`<业务库>.lg-checkpoints.sqlite3`），不同验收库相互隔离；同一未结根 operation 作为 `thread_id` 跨进程复用。检查点只保存稳定键、阶段和状态，不保存连接对象、设备句柄、聊天正文或图片字节；业务数据仍写入现有 SQLite 七表。

默认批次大小为 5，每日职位完成上限为 10，批次冷却为 30 分钟；可用 `BATCH_SIZE`、`DAILY_JOB_LIMIT` 和 `JOB_COOLDOWN_MINUTES` 修改。`--manual` 只跳过冷却，不跳过每日上限。

新职位批次使用固定招呼，不调用 LLM，因此不需要 `LLM_BASE_URL`、`LLM_MODEL` 或 `LLM_API_KEY`。默认招呼是“您好，我是个人求职智能体，代为与您沟通”；本机画像中的 `new_job_greeting` 可覆盖默认句。命令输出单行 JSON。

未读 HR 语义判断则需要完整配置 LLM 接口；相关协议与共享预检见 [LLM 模块说明](llm/AGENTS.md) 和[未读工作流实施计划](docs/BOSS直聘_未读消息工作流_实施计划.md)。

可选视觉审核策略由 `VISUAL_REVIEW_MODE=fallback|always` 控制：默认 fallback 仅在结构证据未知或有歧义时调用视觉模型；always 保持全量调用。可选 promptfoo grader 未配置时回退到 `LLM_*` 配置。

</details>

## 当前能力

这节概括各模块能做什么，以及离线实现和真实设备验收的边界。

| 能力 | 说明 |
|---|---|
| Android 设备原语 | `actions/device/` 提供设备发现与绑定、界面读取、点击/滑动、文本输入和输入法恢复。属于离线实现的设备接口；具体工作流仍按实机范围验收。 |
| BOSS B0–B4 业务动作 | B0 导航、B1 当前可见职位读取、B2 沟通与消息发送、B3 会话读取、B4 会话删除均有离线实现。B4 删除有合成回归，真实删除尚未实机验收。 |
| 新职位批次 | 发现并记录职位，跳过已完成或需对账的职位，使用固定招呼并核验发送；unknown 保留审计并停止、不重放。只有有限实机尝试，整体批次尚未通过实机验收。 |
| 未读 HR 持久化 LangGraph | 正式 CLI 和图内流程已离线接入：预检、识页、筛选、采集与七表持久化、语义判断、顶部三动作、文本回复、异常恢复和收尾。合成 CLI 端到端已覆盖指定异常场景；未读工作流与恢复仍未实机验收。 |
| HR LLM v2 语义适配 | 语义协议、合成画像投影和独立等待话术适配已接入；适配器只返回建议，不执行设备操作、数据库写入或消息发送。 |
| 消息 Inbox | T1–T7 离线已实施；T8 实机部分执行，含 doctor、未读采集、list/show、保守 verify、reply 拦截和 dismiss。正向 verify 与真实发送未达成；T9 export/apply 未实施。Inbox 整体尚未实机验收。 |
| 画像与简历 | 画像初始化、候选导入和人工确认、增量补充及 HTML 简历渲染已有离线实现和合成验证；未实机验收，不读取真实画像作为公开样例。 |
| Job Supervisor | 岗位样本池分析 skill 的 T1–T3 已离线实施；词表 v0 待用户确认，未实机验收，不读取真实画像或业务数据。 |
| 回放语料库 | 阶段 0–2、M4 迁移、视觉预筛和 P1 真机补录已实施；阶段 2 完成判据达成。阶段 3 门槛不满足、不实施；阶段 4 暂缓。离线回放不代表实机验收。 |

<p align="center">
  <img src="docs/assets/readme/architecture.png" alt="job-agent 系统架构图" width="900" />
</p>
<p align="center"><sub>命令行入口连接工作流、BOSS 业务动作、ADB 设备原语和本地数据组件。</sub></p>

### 命令一览

这张表列出常用入口及其主要副作用和限制；命令按 CLI 合同原样书写。

| 命令 | 作用 | 关键限制 |
|---|---|---|
| `python -m cli workflow new-jobs --serial SERIAL [--manual] [--evidence-dir DIR]` | 执行新职位批次。 | 会操作真实 BOSS 应用并可能发送招呼；`--manual` 只跳过冷却；`--evidence-dir` 保存 B1 同次点击前后证据到忽略的本机目录。 |
| `python -m cli workflow unread-messages --serial SERIAL [--db PATH] [--max-conversations N]` | 采集并处理未读 HR 会话。 | 打开会话会消耗未读状态；五类动作默认执行，可用对应 `--no-*` 关闭；unknown 不重放；整体尚未实机验收。 |
| `python -m cli workflow unread-reply --serial SERIAL --conversation CONVERSATION_OR_ITEM` | 按已保存目标处理单个会话。 | `--conversation` 必填；只定位当前目标，不扫列表、不补读历史；发送 unknown 不重放；未实机验收。 |
| `python -m cli workflow chat-shortcut --serial SERIAL --action ACTION [--expect-conversation KEY]` | 操作当前聊天的简历、联系方式入口或关闭预览；`ACTION` 为 `resume`、`confirm-resume`、`wechat`、`confirm-wechat`、`phone`、`confirm-phone` 或 `cancel`。 | 设备操作；`--expect-conversation` 用于关闭预览后的会话核对。 |
| `python -m cli inbox list --needs-review --format json` / `python -m cli inbox show ITEM --format json` | 查看本地 Inbox 清单或正文。 | 显示上次同步结果，不代表手机实时未读；只有 show 向 stdout 输出聊天正文。 |
| `python -m cli inbox reconcile --all --serial SERIAL` | 只读核对并收敛未读恢复的旧 unknown。 | 不发送、不删除；单目标取证有 90 秒上限。 |
| `python -m cli inbox supplement [--item ITEM] [--format text|json]` / `python -m cli inbox supplement --item ITEM --answers-file data/inbox/answers.json` | 导出待补充问题，或回写已确认答案。 | 纯本地操作；不发送消息、不结清待办；答案未确认时保持 `needs_human`。 |
| `python -m cli inbox dismiss ITEM --reason "无需继续处理"` | 关闭指定待办。 | 只处理指定 item；也支持 `--followup-id N` 指定单个 pending 主键。 |
| `python -m cli inbox verify ITEM --serial SERIAL` / `python -m cli inbox verify --all --serial SERIAL` | 在设备上核对 Inbox 待办。 | 证据不足时保持 pending；受同机设备锁约束。 |
| `python -m cli inbox reply ITEM --text-file data/inbox/reply.txt --serial SERIAL` | 发送单条人工原文回复。 | 文件原文及换行保持不变；每次重新核对目标，只发送一次；unknown 不重放。 |
| `python -m cli query jobs [--pending] [--limit N] [--platform PLATFORM] [--db PATH]` | 只读查询已采集职位。 | 不修改业务库。 |
| `python -m cli profile init`, `python -m cli profile import`, `python -m cli profile apply`, `python -m cli profile render`, `python -m cli profile pending`, `python -m cli profile extract` | 初始化、导入、确认、渲染或补充画像。 | 纯本地；导入/抽取候选须经显式确认，未确认内容不转为可答事实。 |
| `python -m cli workflow cleanup --serial SERIAL --dry-run` / `python -m cli workflow cleanup --serial SERIAL --delete` | 扫描或正式清理超期手机端会话。 | 必须明确二选一；dry-run 只读，delete 有删除副作用；先核验未筛选状态并审计，unknown 停止，保留本地记录。 |
| `python -m cli doctor check` / `python -m cli doctor fix` / `python -m cli doctor {status,adb,database,workflow}` | 检查环境、执行支持的本地初始化，或诊断 ADB、数据库和工作流。 | 未读检查默认共享预检和合成 LLM 探针，可用 `--no-probe-llm` 关闭；其他检查仅在显式 `--probe-llm` 时启用，fix 不接受该选项。检查不等于实机工作流验收。 |
| `python -m cli auto plan` / `python -m cli auto run --serial SERIAL` | 生成只读调度建议，或启动 supervisor。 | plan 不执行任务；run 先只读 reconcile，再无总时效运行未读；新职位和清理仍受各自预算约束，尚未实机验收。 |
| `python -m cli market analyze` / `python -m cli market html-verify` | 对岗位样本池执行只读分析，或校验外部 agent 生成的 HTML 报告。 | 结果写入本机忽略目录；HTML 默认由程序模板确定性生成（`--html-style default`），显式 `agent`/`model` 才改用外部 agent 或 CLI 模型；画像映射缓存按画像/词表版本和事实内容寻址，可用 `--refresh-profile-map` 刷新。 |

`auto run` 在未读前先只读执行 `inbox reconcile --all`，并以 `--max-seconds 0` 运行未读（归一为无总时效，图递归上限 50,000）；`new-jobs` 与 `cleanup` 仍受 `workflow_timeout_s` 及其额外 60 秒子进程硬超时约束。`workflow` 命令帮助列出了各工作流及其选项。

## 未读 HR 工作流

这节说明未读批次的动作授权、持久化和异常处理边界。

<details>
<summary>入口、授权与风险</summary>

运行入口：

```powershell
python -m cli workflow unread-messages --serial SERIAL
python -m cli workflow unread-messages --serial SERIAL --no-authorize-replies
python -m cli workflow unread-messages --serial SERIAL --no-authorize-delete-rejected
```

打开未读会话会消耗未读状态，因此五类动作默认全部执行：文本回复（`--authorize-replies`）、发简历（`--authorize-resume`）、换微信（`--authorize-wechat`）、换电话（`--authorize-phone`），以及对明确拒绝（`intent=rejected`）会话执行手机端删除（`--authorize-delete-rejected`）。五类动作各自可用对应的 `--no-*` 开关关闭；关闭后仍进行决策和审计，但不执行该动作副作用。默认执行和关闭开关两种模式均未实机验证。

正式工作流由持久化 LangGraph 执行：首次前台读取与切换复核、识页、未读筛选、列表循环、采集与七表快照、基于已存上下文的语义判断、顶部发简历/换微信/换电话、文本回复、异常单步恢复、筛选恢复和收尾。

<p align="center">
  <img src="docs/assets/readme/unread-workflow.png" alt="未读 HR 持久化工作流图" width="900" />
</p>
<p align="center"><sub>可恢复的审核 hold 与 unknown 保留证据并回到列表继续；不确定副作用不重放。</sub></p>

动作前按稳定键原子预留并写入 `inflight`；发送或顶部动作的 unknown 不重放，写入待办供后续只读核对。只有确定无副作用的失败允许一次有界恢复后重试一次。

删除仅作用于手机端被明确拒绝的会话，保留本地 `hr_conversations` 与 `hr_messages` 记录；每次尝试写入一条 `rejected_delete` 审计决定。内嵌卡和真实弹窗分别识别。顶部入口按当前聊天 XML 的唯一精确标签分类，可执行入口最多点击一次，请求中或已完成状态跳过；标签缺失、重复或未知时才使用视觉审核。联合审核整体 hold 时三项均不可绕过、不降级、不点击，保留 pending discovery 并返回列表继续；设备或页面不可用、返回失败仍暂停。三项动作之后用一帧联合确认，最多用主模型重试一次；仍失败则记录待核对并返回列表继续，不重放。

采集页面与身份可读时，采集审核 hold 或不确认会保留 pending discovery 与部分快照，不写正式消息或 complete、不发送；先落审计，再返回列表继续。证据帧、身份或页面不可用仍暂停。

采集结果本身不可判断（例如没有 HR 文本入站）时，保留会话观察与部分快照，将 `unread_discovery` 记为 `needs_review`，不写正式消息或 complete，然后返回列表继续扫描后续未读，不结束整批；页面、身份或证据不可用时仍暂停。

若 `intent=needs_human`、人工处理原因仅为附件/联系方式、原回复模式为 `none` 或 `human_review`，且至少一个顶部动作获授权并未设置 `skip_top_actions`，程序可生成固定确认句“简历已经发您了，方便的话我们可以进一步沟通。”；不要求顶部动作结果为 `performed`。还涉及薪资、面试、档期、上下文不完整或可疑请求时仍转人工处理。

拒绝删除结果为 unknown 时写入 `unknown_delete` 待办，只读返回消息列表；筛选状态可确认时继续，否则暂停，绝不二次删除。恢复断点因身份无法唯一定位时，记 `not_performed` 并回到新扫描，不阻塞后续会话；审计失败仍暂停。

LLM 配置只从本机 `.env` 读取。未读两种入口在打开数据库、创建设备或消耗未读前执行共享配置/画像/提示词/隐私预检和固定合成连通性探针；失败返回 `preflight_failed` 与稳定原因码，不启动工作流。

</details>

## 单会话回复

这节说明如何只处理一个已保存的 HR 会话，以及它返回哪些结果。

<details>
<summary>定位、发送与输出字段</summary>

`--conversation` 必填，接受精确 `conversation_key` 或 Inbox `item_id`，且目标会话必须已保存到业务库。目标模式不应用未读筛选、不扫描消息列表、不补读聊天历史；按已保存引用打开指定会话，允许会话已读。非明确拒绝时依次处理发简历、换微信、换电话，再按语义草稿回复；明确拒绝时跳过顶部动作并进入默认开启的拒绝删除分支。

单会话模式的回复、简历、微信、电话动作默认开启，可分别用 `--no-authorize-replies`、`--no-authorize-resume`、`--no-authorize-wechat`、`--no-authorize-phone` 关闭；拒绝删除也有 `--no-authorize-delete-rejected` 开关。默认授权和关闭开关均未实机验证。

披露状态未知按未披露处理：允许生成草稿，并在末尾追加画像 `identity.disclosure`。如果 `intent=needs_human`、人工处理原因仅为附件/联系方式，原回复模式为 `none` 或 `human_review`，且至少一个顶部动作获授权并未设置 `skip_top_actions`，程序可生成固定确认句“简历已经发您了，方便的话我们可以进一步沟通。”；不要求顶部动作结果为 `performed`。若还涉及薪资、面试、档期、上下文不完整或可疑请求，仍转人工处理。

stdout 输出单行 JSON，字段为 `status`（`sent|no_reply|not_found|blocked|unknown`）、`reason`、`response_mode`、`intent`、`conversation_key`、`action_result`、`message_key`、`locate_scans`（目标模式为 0）、`phase_timings` 和 `actions`（resume/wechat/phone/reply 各为 `performed|not_performed|unknown|skipped`）。发送前核对同一聊天上下文，unknown 不重放；同一入站 `message_key` 已有 performed 回复时不重复发送，已有 pending/unknown 时阻断且不重放。

</details>

## 消息 Inbox

这节说明本地待办如何同步、核对、补充和回复。

<details>
<summary>清单、正文、补充与设备操作</summary>

先通过 `workflow unread-messages` 同步采集。Inbox 只显示上次同步结果，不代表手机实时未读。`list/show/dismiss` 只使用 `.env` 指定的 SQLite 库，不操作设备或调用模型；同联系人展示组不作为写入身份。只有 `show` 向 stdout 输出聊天正文，其他命令输出清单字段或单行脱敏 JSON。设备命令结果带 `operation_id`、状态和计数；退出码 0 表示动作完成，2 表示参数/配置错误，1 表示失败或未知。完整扫描得到 missing/ambiguous 属于核对完成；范围不足的 unverified、blocked 和 unknown 返回 1。

`supplement` 先导出 pending followup 对应的问题，再将用户确认后的答案 JSON 回写 profile 并生成 ResumeData JSON。答案格式示例：`{"answers":[{"fact_id":"years_experience","text":"...","confirmed":true}]}`。未确认答案保持 `needs_human`；补充不会发送消息或结清待办，followup 仍需显式 reply 或 dismiss。

`reply` 命令本身即授权：UTF-8 文件中的原文和换行保持不变，不追加披露、不二次确认，并拒绝空白文本。发送前重新核对目标入站，只发送一次；成功后同会话最新入站 pending 记为 answered，更早片段记为 superseded；unknown 保留审计、不重放。已有人工/自动回复或会话级图动作未决时显示 reconcile 并阻止发送；dismiss 仍可用于人工收尾。

所有 CLI 设备工作流按去除首尾空白后的 serial 共用同机 OS 文件锁，覆盖 verify/reply/unread-messages/unread-reply/cleanup/new-jobs/chat-shortcut。锁被占用时立即返回 `device_busy`，不等待、不抢占；进程退出自动释放。该锁不保证跨主机排他。`verify/reply` 支持 `--max-seconds`（默认 90 秒）。清理会跳过有 pending 待办的会话，并保留精确 pending 匹配和历史同联系人保守保护；Inbox 实现仍使用现有七表，不做数据库迁移。

T8 实机部分执行结果不代表 Inbox 整体通过：正向 verify 和真实发送未达成，T9 export/apply 尚未实施。

</details>

## 消息清理

这节说明 dry-run 扫描与正式删除批次的差别和停止条件。

<details>
<summary>清理模式与保留范围</summary>

必须显式选择且只选择一个模式：

```powershell
python -m cli workflow cleanup --serial SERIAL --dry-run
python -m cli workflow cleanup --serial SERIAL --delete
```

`--dry-run` 只读扫描；`--delete` 执行正式删除，先确认未筛选状态并写审计，再逐项删除；遇到 unknown 即停止，完成后保持未筛选状态。删除动作只作用于手机端会话，本地数据库记录保留。连续性遍历使用保留相邻视口重叠的小步滚动；实际滚动量仍需实机校准。保留期默认 `MESSAGE_CLEANUP_DAYS=7`，按严格的 N 个 24 小时计算。B4 删除有合成回归，但真实删除尚未实机验收；列表底部 30 天边界尚未证明。

</details>

## 画像初始化与简历

这节说明如何在本机建立画像候选、人工确认事实并生成简历。

<details>
<summary>纯本地画像命令与确认规则</summary>

换人时可用纯本地 `profile` 命令初始化画像：

```powershell
python -m cli profile init --profile llm/profile/alice.local.json --disclosure "个人求职智能体代为沟通" --salary-floor-k 20
python -m cli profile import --from data/resume-input.md --profile llm/profile/alice.local.json --out data/profile/candidates.json
python -m cli profile apply --candidates data/profile/candidates.json --confirm-ids imp_xxx --profile llm/profile/alice.local.json
python -m cli profile render --profile llm/profile/alice.local.json --template modern
python -m cli profile pending --db data/alice.sqlite3 --profile llm/profile/alice.local.json
python -m cli profile extract --db data/alice.sqlite3 --profile llm/profile/alice.local.json
```

`import` 只接受约定标题合同的 Markdown/文本或 ResumeData JSON，并产出全部待确认候选；`apply` 仅经 `--confirm-ids` 或 `--confirm-all` 将候选转为可答事实，未确认内容保持 `needs_human`。`extract` 只从人工已核验答复抽取待确认候选并输出完整快照；仍须经 `apply` 确认保留和选中条目。工作流可用 `--profile PATH` 指定画像，支持 new-jobs、unread-messages、unread-reply 与 inbox show。建议每人使用独立画像和业务库。

设计与实现记录见[画像初始化与增量补充设计说明](docs/job-agent_画像初始化与增量补充_设计说明.md)。

</details>

## 岗位市场分析

Job Supervisor 只读分析已采集的岗位样本池与本机已确认画像：统计标签需求分布、共同出现组合和时间变化，再按画像证据强度生成差距矩阵、优先补强项与简历调整方向。统计、缺口矩阵、优先级和报告数字由程序确定性计算；模型只处理受限的 JD 标签抽取、画像标签映射或显式选择的页面生成。抽取失败的岗位不计入标签出现次数，但仍保留在样本分母并披露失败数与错误码；报告只反映已采集样本，不代表全市场。

<p align="center">
  <img src="docs/assets/readme/market-report.png" alt="Job Supervisor 岗位市场报告页首屏（虚构样本演示）" width="900" />
</p>
<p align="center"><sub>市场报告页首屏（虚构样本演示）：封面显示样本规模、抽取成功/失败与出现最多的标签；默认 HTML 由程序模板确定性生成（`--html-style default`），不调用模型生成页面，同时输出 Markdown 报告。</sub></p>

运行入口（默认数据库与画像路径来自本机配置，结果写入被忽略的 `data/reports/`）：

```powershell
python -m cli market analyze --title-contains 后端 --since 2026-09-01 --profile llm/profile/profile.local.json
```

可选 `--db`、`--platform boss|liepin`、`--until`、`--location-contains`、`--max-jobs`、`--out`；JD 标签抽取和画像映射使用独立缓存，`--refresh-extractions` 与 `--refresh-profile-map` 可分别刷新。详细合同见[Job Supervisor 技能实施计划](docs/job-agent_JobSupervisor技能_实施计划.md)。

## 环境检查与测试

这节列出本机诊断、静态检查和自动化测试命令，以及它们不能证明什么。

只读检查本机配置、ADB、设备和项目环境：

```powershell
python -m cli doctor check --json
python -m cli doctor fix
```

在安装了 `requirements-dev.txt` 的项目 `.venv` 后运行静态检查和测试：

```powershell
python -m ruff check .
python -m unittest discover -s tests -v
python -m unittest discover -s tests/test_workflows -v
```

Ruff 版本由 `requirements-dev.txt` 固定为 `ruff==0.17.7`；`pyproject.toml` 提供 Ruff 配置，需使用安装了开发依赖的项目 `.venv` 解释器。CI 在 push 和 pull request 时运行 Ruff、gitleaks 密钥扫描及 unit tests（Ubuntu 与 Windows）；CI 不读取 `.env`、真实画像、业务库或回放语料，缺语料用例会 skip，skip 不算覆盖通过。gitleaks 配置见根目录 `.gitleaks.toml`，仅窄放行测试/文档中的虚构合成业务键赋值。

doctor 检查、自动测试和 CI 都不操作真实 BOSS 业务流程，也不能替代实机验收。实机只读设备检查可用 `adb version`、`adb devices -l`；工作流是否通过仍以实际设备验收为准。设备动作和工作流 trace 写入本机忽略的 `data/`。

## 回放语料库（离线回归）

这节说明历史页面回放能验证什么、需要哪些本机语料，以及当前实施阶段。

`data/acceptance/` 中的取证帧可构建成结构化 catalog，用于离线回归解析和只读动作；不连接设备、不调用模型、不写业务库。它检验解析逻辑对历史真实页面是否仍正确，不代表工作流通过实机验收。

日常回放、提交门禁和全量测试：

```powershell
python scripts/replay_gate.py
python scripts/install_git_hooks.py
python scripts/replay_gate.py --full
```

本地 pre-commit 钩子只在本机生效、不提交；暂存内容涉及 `actions/boss/` 或 `tests/replay/` 时运行门禁，可用 `git commit --no-verify` 临时跳过。加入新帧后重建 catalog：

```powershell
python -m tests.replay.build_catalog
```

让新帧进入严格断言前，按维护者已批准的视觉预筛数据流审核：

```powershell
python -m tests.replay.prescreen --limit 60
python -m tests.replay.prescreen --write-audit-sheet data/analysis/replay/audit-sheet.md
python -m tests.replay.prescreen --promote-audited --sample-size 24 --errors 0
```

<details>
<summary>语料状态、门槛和已知限制</summary>

阶段 0–2、M4 迁移、视觉预筛与 P1 真机补录已实施；阶段 2 完成判据达成。阶段 3 门槛不满足，不实施；阶段 4 暂缓。新增语料预筛每批最多 60 次模型调用；三方一致才标为 `llm_screened`。人工抽检通过后，升格样本须至少占 10% 且不少于 10 帧，错误率不高于 2%，否则拒绝且不改 catalog。

语料与 catalog 都在被忽略的 `data/` 下。新克隆或新 worktree 没有语料时，回放测试会 skip；语料不完整、catalog 引用缺失文件、结构损坏或只有无法配对的散落 XML 时也会 skip。门禁会标明“覆盖不完整”，skip 不算通过。回放与钩子只做离线回归；发送、删除、时序和输入法仍需真机验证。

新帧的输入文件合同为 `<phase>-ui.xml`、`<phase>-screen.png`、`<phase>-foreground.json` 和含 `screen_size` 的 `<phase>.json`。catalog 重建会按 `frame_id` 保留已有标签。

</details>

## 项目文档

这节按主题列出项目合同、实施状态和贡献要求的进一步说明。

| 文档 | 内容 |
|---|---|
| [BOSS 业务动作设计](docs/BOSS直聘_第二层业务动作_设计说明.md) | BOSS 导航、职位读取、沟通发送、未读会话和清理动作的设计与接口范围。 |
| [新职位批次实施计划](docs/BOSS直聘_新职位批次工作流_实施计划.md) | 新职位合同、实现状态、实机证据和未完成项。 |
| [未读消息工作流实施计划](docs/BOSS直聘_未读消息工作流_实施计划.md) | 未读 HR 语义决策、持久化工作流合同、合成评估和阶段状态。 |
| [消息 Inbox 实施计划](docs/BOSS直聘_消息Inbox工作流_实施计划.md) | 本地待办、设备核对、人工回复、清理保护与实机验收状态。 |
| [消息清理工作流实施计划](docs/BOSS直聘_消息清理工作流_实施计划.md) | dry-run 与正式删除的合同、审计、恢复及待确认边界。 |
| [自动工作编排设计说明](docs/BOSS直聘_自动工作编排_设计说明.md) | `auto plan` 调度建议与 `auto run` 执行边界。 |
| [聊天顶部入口工作流](docs/BOSS直聘_聊天顶部入口工作流_实施计划.md) | 当前会话中的发简历、交换联系方式和取消预览操作。 |
| [画像初始化与增量补充设计说明](docs/job-agent_画像初始化与增量补充_设计说明.md) | 画像初始化、候选事实确认和运行期缺失事实补充。 |
| [Job Supervisor 技能实施计划](docs/job-agent_JobSupervisor技能_实施计划.md) | 样本池岗位需求分析、个人差距分析及当前阶段状态。 |
| [回放语料库实施计划](docs/job-agent_回放语料库_实施计划.md) | 离线语料构建、回放门禁、阶段状态和未覆盖范围。 |
| [Skill 管理与 Agent 配置指南](docs/Skill管理与Agent配置指南.md) | skill 入口、同步副本和维护流程。 |
| [数据库 ER 图](docs/数据库_ER图.md) | 当前 SQLite 业务库的实体关系概览。 |
| [数据库 Schema 设计说明](docs/数据库_Schema_设计说明.md) | 表结构、索引、视图及迁移边界。 |
| [配置说明](config/AGENTS.md) | `.env` 配置项及校验约束。 |
| [贡献指南](CONTRIBUTING.md) | 本地开发检查、CI 口径和公开仓库脱敏规范。 |

## 边界与限制

这节汇总设备读取范围、未验收流程和公开仓库的数据边界。

- 职位读取受当前可见页面限制，不保证取得完整职位描述。
- 猎聘业务动作和跨平台批次尚未实现。
- 新职位批次只有有限实机尝试，整体尚未通过实机验收；未读 HR、Inbox、清理、单会话回复和自动 supervisor 均有各自未验收范围，详情见对应实施计划。
- `auto run` 的未读任务无总时效，前置 reconcile 只读收敛旧 unknown；新职位剩余预算不高于 60 秒时会在打开职位前停止，不派发沟通或发送副作用。上述合同与遗留草稿哈希替换均为离线更新，未实机复验。
- Inbox 反映上次同步，不是手机实时未读；单会话回复只处理已保存目标，不打开其他会话、不补读历史。
- 回放、合成数据、mock、CI 或自动化测试通过都不等于工作流实机通过。发送、删除、时序、输入法及恢复行为仍须按范围实机验证。
- 正式数据库迁移没有在 `data/` 下真实业务库执行；数据库第一、二批只在代码和临时库验证。
- `.env`、真实画像、真实聊天、凭据、数据库和 trace 仅留在本机忽略目录，禁止提交。

贡献前请阅读[贡献指南](CONTRIBUTING.md)，了解本地检查与公开仓库脱敏要求。
