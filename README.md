# job-agent

用 Android ADB 辅助个人求职者处理 BOSS 直聘新职位批次的工具，使用 Python 标准库、Pydantic v2 和 SQLite。

**当前状态（2026-12-07）：** BOSS 新职位批次已在真实设备上进行有限验证；最近一次续跑在后续职位详情导航返回 `timeout/unknown` 后停止。整体批次尚未通过实机验收。未读 HR 工作流已接入正式 CLI、SQLite 九表、共享预检、语义决策、待办和授权发送，并新增异常弹窗取证、单步恢复与断点续接的离线实现；合成 CLI 端到端已覆盖第 21 节六类异常、人工关闭弹窗、预算耗尽和进程重启，但未读工作流与恢复仍未实机验收。自动化测试通过不代表真实设备工作流通过。

## 当前能力

- 设备原语（`actions/device/`，原 D0–D3 Android 设备接口）：设备发现与绑定、界面读取、点击/滑动、文本输入和输入法恢复。
- BOSS 业务动作：B0 导航、B1 当前可见职位读取、B2 沟通与消息发送、B3 会话读取。
- BOSS 新职位批次：发现并记录职位，按既有状态跳过已完成职位，使用固定招呼并核验发送结果；遇到未知结果时停止并保留现场。
- SQLite 本地记录、JSONL 操作 trace，以及 `doctor` 环境检查和 CLI。
- 未读 HR 语义协议、合成画像投影、独立等待话术、未读筛选扫描、完整聊天快照、待办与授权回复；异常弹窗支持有界取证、受限恢复计划和单步确认，断点复用九表持久化。
- HR LLM v2 语义协议、合成画像投影和独立等待话术适配；只返回建议，不执行设备操作、数据库写入或发送。
- 未读 HR 正式工作流已迁移到持久化 LangGraph：CLI 只做预检/装配/单行输出，图内完成首次前台读取与切换复核、识页、筛选、列表循环、完整快照落九表、基于已存上下文的语义判断、发简历/换微信/换电话三项动作、文本回复、异常单步恢复、筛选恢复和收尾。业务键包含动作类型，同会话的简历、微信、电话各自独立，文本回复按入站键去重；设备动作前按稳定键原子预留并写 `inflight`，`unknown` 只观察不重放。顶部三项需 `--authorize-resume/--authorize-wechat/--authorize-phone` 显式授权，与 `--authorize-replies` 独立；明确拒绝（`intent=rejected`）后的手机端会话删除默认执行，可用 `--no-authorize-delete-rejected` 关闭（未实机验证）；内嵌卡与真实弹窗分别识别。工作树外合成验收已完成，实机单会话验收仍待执行。

本地 Inbox 已离线实施，支持清单、正文详情、关闭待办、设备只读核对及单条人工原文回复；清理会跳过有 pending 待办的会话。Inbox 尚未实机验收。猎聘动作和跨平台批次尚未实现。职位读取范围受当前可见页面限制，不保证获得完整职位描述。工作流状态、实机记录和限制见[新职位批次实施计划](docs/BOSS直聘_新职位批次工作流_实施计划.md)。

## 环境要求

- Python 3.13
- Android SDK Platform-Tools（提供 `adb`）
- Android 设备及已启用并授权的 ADB 调试

项目依赖 Python 标准库、Pydantic v2、同步 LangGraph（含 SQLite checkpointer）和 Pillow。`requirements.txt` 固定了在本机 Python 3.13 验证过的图运行时版本；ADB 独立于 Python 环境安装。

图运行时会为每个业务库写一个同名检查点文件（`<业务库>.lg-checkpoints.sqlite3`），不同验收库相互隔离；同一未结根 operation 作为 `thread_id` 跨进程复用。检查点只保存稳定键、阶段和状态，不保存连接对象、设备句柄、聊天正文或图片字节。业务数据仍只写现有 SQLite 九表。

## 快速开始

在 Windows PowerShell 中，从仓库根目录运行：

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
python -m cli doctor check
adb devices -l
```

按需编辑 `.env`。配置文件只从仓库根目录的 `.env` 读取，不读取系统环境变量；数据库和 trace 默认分别写入 `data/job_agent.sqlite3` 与 `data/logs/`。新职位批次的固定招呼不调用 LLM 服务，因此不需要 `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY`；招呼文案默认使用通用句，可在本机 `llm/profile/profile.local.json` 的 `new_job_greeting` 字段覆盖。

确认 `adb devices -l` 中目标设备为 `device` 状态后，可先查看命令帮助：

```powershell
python -m cli workflow --help
```

执行一个 BOSS 新职位批次：

```powershell
python -m cli workflow new-jobs --serial SERIAL
```

将 `SERIAL` 替换为 `adb devices -l` 显示的设备序列号。命令会操作真实 BOSS 应用，可能发起沟通并发送固定招呼。默认模式遵守批次冷却；如果你已确认要立即运行本次批次，可使用 `--manual` 跳过冷却。每日职位上限在两种模式下都生效。

```powershell
python -m cli workflow new-jobs --serial SERIAL --manual
```

新职位命令始终输出单行 JSON。默认批次大小为 5，每日完成上限为 10，批次冷却为 30 分钟；可在 `.env` 中通过 `BATCH_SIZE`、`DAILY_JOB_LIMIT` 和 `JOB_COOLDOWN_MINUTES` 修改。该工作流使用固定招呼，不调用 LLM：默认句为“您好，我是个人求职智能体，代为与您沟通”，画像配置 `new_job_greeting` 时以其覆盖。

未读 HR LLM 协议与共享预检接口见 [`llm/AGENTS.md`](llm/AGENTS.md) 和[未读工作流实施计划](docs/BOSS直聘_未读消息工作流_实施计划.md)。语义适配器、doctor/CLI、待办和等待话术已离线接线；实机验收范围仍以实施计划记录为准。

## 消息 Inbox

先通过 `workflow unread-messages` 同步采集。Inbox 显示上次同步结果，不能代表手机实时未读。`list/show/dismiss` 只使用 `.env` 的既有 SQLite 库，不操作设备或调用模型。

```powershell
python -m cli inbox list --needs-review --format json
python -m cli inbox show ITEM --format json
python -m cli inbox supplement [--item ITEM] [--format text|json]
python -m cli inbox supplement --item ITEM --answers-file data/inbox/answers.json
python -m cli inbox dismiss ITEM --reason "无需继续处理"
python -m cli inbox verify ITEM --serial SERIAL
python -m cli inbox verify --all --serial SERIAL
python -m cli inbox reply ITEM --text-file data/inbox/reply.txt --serial SERIAL
```

`ITEM` 使用清单中的精确 `item_id` 或会话键；同联系人展示组不作为写入身份。`show` 是唯一向 stdout 输出聊天正文的 Inbox 命令。其余命令输出清单字段或单行脱敏 JSON；`verify/reply/dismiss` 的结果带 `operation_id`、状态和计数。退出码 0 表示动作完成，2 表示参数/配置错误，1 表示失败或未知；完整扫描得到 missing/ambiguous 属于核对完成，范围不足 unverified、blocked 与 unknown 返回 1。

`supplement` 是纯本地命令：先导出 pending followup 对应的问题，再将用户确认后的答案 JSON 回写 profile 并生成 ResumeData JSON。答案格式为 `{"answers":[{"fact_id":"years_experience","text":"...","confirmed":true}]}`；未确认答案保持 `needs_human`。补充不会发送消息或结清待办，followup 仍需显式 `reply` 或 `dismiss`。

换人时可用纯本地 `profile` 命令初始化画像（设计见 [画像初始化与增量补充设计说明](docs/job-agent_画像初始化与增量补充_设计说明.md)）：

```powershell
python -m cli profile init --profile llm/profile/alice.local.json --disclosure "个人求职智能体代为沟通" --salary-floor-k 20
python -m cli profile import --from data/resume-input.md --profile llm/profile/alice.local.json --out data/profile/candidates.json
python -m cli profile apply --candidates data/profile/candidates.json --confirm-ids imp_xxx --profile llm/profile/alice.local.json
python -m cli profile render --profile llm/profile/alice.local.json --template modern
python -m cli profile pending --db data/alice.sqlite3 --profile llm/profile/alice.local.json
python -m cli profile extract --db data/alice.sqlite3 --profile llm/profile/alice.local.json
```

`import` 只接受约定标题合同的 Markdown/文本或 `ResumeData` JSON 并产出全待确认候选；`apply` 只经显式 `--confirm-ids`/`--confirm-all` 转可答，未确认保持 `needs_human`。`extract` 只从人工已核验答复抽取待确认候选并输出完整快照（仍须经 `apply` 确认保留条目与选中条目）。工作流可用 `--profile PATH` 指定画像（`new-jobs`/`unread-messages`/`unread-reply`/`inbox show`），建议每人使用独立画像与业务库。

`reply` 命令即本条授权：UTF-8 文件中的原文及换行保持不变，不追加披露、不二次确认；拒绝空白文本。每次发送重新核对目标入站，只发送一次。成功后将同会话最新入站的 pending 记为 answered，更早片段记为 superseded；未知发送保留审计，不重放。已有人工/自动回复或会话级图动作未决时显示 reconcile 并阻止发送；`dismiss` 仍可用于人工收尾。

所有 CLI 设备工作流按去除首尾空白后的 serial 共用同机 OS 文件锁，覆盖 `verify/reply/unread-messages/unread-reply/cleanup/new-jobs/chat-shortcut`；占用时立即返回 `device_busy`，不等待、不抢占，进程退出自动释放。锁不承诺跨主机排他。`verify/reply` 支持 `--max-seconds`（默认 90）、`--monitor` 或 `--quiet`，沿用下述监控入口。清理保留精确 pending 匹配和历史同联系人保守保护；数据库仍是九表，无迁移。实现及未测范围见[Inbox 实施计划](docs/BOSS直聘_消息Inbox工作流_实施计划.md)，当前为“离线已实施，未实机”。

未读 HR 批次入口为 `python -m cli workflow unread-messages --serial SERIAL`。打开未读会话本身已消耗未读状态，因此五类动作默认全部执行：文本回复（`--authorize-replies`）、发简历（`--authorize-resume`）、换微信（`--authorize-wechat`）、换电话（`--authorize-phone`）与明确拒绝（`intent=rejected`）后的手机端会话删除（`--authorize-delete-rejected`）。每个开关都可用对应的 `--no-*` 关闭；关闭后该动作只走既有的决策/审计路径，不产生设备副作用。

```powershell
# 默认执行全部动作
python -m cli workflow unread-messages --serial SERIAL
# 只关闭文本回复，其余动作仍执行
python -m cli workflow unread-messages --serial SERIAL --no-authorize-replies
# 关闭默认删除
python -m cli workflow unread-messages --serial SERIAL --no-authorize-delete-rejected
```

风险提示：默认会向 HR 自动发送文本回复、请求交换简历/微信/电话，并删除被判为明确拒绝的会话，请确认在无人值守时仍可接受。删除只作用于手机端会话（B4 `delete_conversation`），保留本地 `hr_conversations`/`hr_messages` 记录；每次尝试写一条 `rejected_delete` 审计决定。结果 `unknown` 或 `effect_may_have_occurred=true` 一律立即停止且不重试；只有“确定无副作用”的失败允许一次有界恢复后再试一次，仍失败即停止。默认执行与 `--no-*` 关闭均尚未实机验证。

顶部发简历/换微信/换电话先按当前聊天 XML 的唯一精确标签分类：可执行入口直接点击一次，请求中或已完成状态跳过；标签缺失、重复或未知时才用视觉审核。三个动作完成或跳过后统一采集一帧联合确认最终状态，失败最多重试一次，两次均使用主模型 `LLM_MODEL`；连通性由启动合成探针检查。确认仍失败以 `top_entry_confirm_unavailable` 暂停，不重放动作。其他未读视觉审核仍由 `VISUAL_REVIEW_MODE=fallback|always` 控制；模型配置只从本机 `.env` 读取。本流程尚未实机验证。

## 单会话回复入口

批量未读工作流要扫描列表、采集并补读历史，单个会话耗时较长。若已有一个会话需要回复，可用单会话入口只处理它：

```powershell
python -m cli workflow unread-reply --serial SERIAL --conversation CONVERSATION_OR_ITEM
```

`--conversation` 必填，接受精确 `conversation_key` 或 Inbox `item_id`，且该会话必须已在业务库保存。目标模式不应用未读筛选、不扫描消息列表、不补读聊天历史；按已保存引用直接打开指定会话，允许会话已读。非明确拒绝沿正式图按顺序执行发简历、换微信、换电话，再按语义草稿回复；明确拒绝跳过顶部动作并进入默认开启的 `rejected_delete` 分支。四类动作默认开启，分别可用 `--no-authorize-resume`、`--no-authorize-wechat`、`--no-authorize-phone`、`--no-authorize-replies` 关闭。

披露状态未知按未披露处理：允许模型生成草稿，并在末尾追加画像 `identity.disclosure`。附件/联系方式类请求若原决定仅因附件/联系方式需要人工处理，且三个顶部动作至少有一项本次确认为 `performed`，则程序以固定句 `简历已经发您了，方便的话我们可以进一步沟通。` 生成草稿并继续回复；混有薪资、面试、档期、上下文不完整或可疑请求等原因时仍保留人工处理。顶部动作没有任何一项确认为 `performed` 时不生成该确认句。

输出单行 JSON：`status`（`sent|no_reply|not_found|blocked|unknown`）、`reason`、`response_mode`、`intent`、`conversation_key`、`action_result`、`message_key`、`locate_scans`（目标模式为 0）、`phase_timings` 与 `actions`（resume/wechat/phone/reply 各为 `performed|not_performed|unknown|skipped`）。发送前仍核对同一聊天上下文，发送结果 unknown 不重放；点击次数、身份定位、数字兜底等合同保持不变。该目标模式尚未实机验证。

约束：仍只读取当前可见聊天上下文，不打开其它会话；发送前复用正式图的同上下文核对和发送帧审核。同一入站 `message_key` 已有 `performed` 回复时不重复发送，已有 `pending`/`unknown` 时阻断且不重放。复用九表审计；默认授权及关闭开关均未实机验证。

## 运行监控

每次通过 CLI 运行工作流时，默认会在 stderr 提示两行中文，建议另开一个 CLI 终端运行监控命令跟随本次运行；stdout 仍是工作流自己的单行 JSON，提示不会混入其中。用 `--quiet` 可关闭这两条提示。

```powershell
# 跟随最近一次运行（启动提示给出的命令）
python -m cli doctor monitor --latest --follow

# 运行结束后按结果 JSON 里的 operation_id 精确查看（结束提示给出的命令）
python -m cli doctor monitor --operation OPERATION_ID --follow
```

常用参数：

- `--latest`：选择最近一次写入的运行，不区分工作流。
- `--operation ID`：按 `operation_id` 选择本次运行，精确且可复现。
- `--follow`：持续跟随，进程运行中实时刷新；省略时只打印当前已有事件。
- `--summary`：输出阶段与耗时汇总，适合运行结束后查看。
- `--stop-request`：向选中运行写入停止哨兵，工作流在安全断点（例如清理批次两条删除之间）停止并返回 `stop_requested`，已发生的动作保留、不重试。

监控可看到每次运行的阶段、活跃节点/分支、在途与并行 LLM 调用、耗时分布和错误；消息清理批次还会显示候选身份短哈希、是否超期、审计与删除结果。监控是只读的：只记录事件枚举与耗时，不含聊天正文、姓名、联系人或本机路径，也不会改变工作流结果或退出码。

## 环境检查与测试

`doctor check` 用于只读检查本机配置、ADB、设备和项目环境；`doctor fix` 可执行项目支持的本地初始化：

```powershell
python -m cli doctor check --json
python -m cli doctor fix
```

运行仓库自动检查：

```powershell
python -m unittest discover -s tests -v
```

这些检查不操作真实 BOSS 业务流程，也不替代实机验收。设备动作和工作流运行记录写入本机 `data/`，该目录已加入 `.gitignore`。

## 回放语料库（离线回归）

把 `data/acceptance/` 里的真实取证帧转成结构化 catalog，离线回归解析与只读动作，不连设备、不调模型、不写业务库。它证明的是"解析逻辑对历史真实页面仍然正确"，**不等于**工作流实机通过。

日常用法：

```powershell
# 1. 改了解析代码后跑一遍（约 40 秒）
python scripts/replay_gate.py

# 2. 提交前自动跑：安装本地 pre-commit 钩子（只在本机生效，不提交）
python scripts/install_git_hooks.py
# 之后 git commit 时，若暂存内容涉及 actions/boss/ 或 tests/replay/，会自动跑门禁
# 临时跳过用 git commit --no-verify

# 3. 更严格：跑全量测试
python scripts/replay_gate.py --full
```

加入新帧（例如真机补录取证后）：

```powershell
# 按 <phase>-ui.xml + <phase>-screen.png + <phase>-foreground.json + <phase>.json(screen_size) 落盘后：
python -m tests.replay.build_catalog          # 重建 catalog，已有标签按 frame_id 保留
```

需要让新帧进入严格断言时（维护者已批准视觉预筛数据流）：

```powershell
# 4. 离线预筛：每批最多 60 次模型调用，三方一致才记为 llm_screened
python -m tests.replay.prescreen --limit 60

# 5. 导出人工抽检清单（中文类别 + 截图路径），逐帧看图确认
python -m tests.replay.prescreen --write-audit-sheet data/analysis/replay/audit-sheet.md

# 6. 抽检通过后升格：样本需 ≥10% 且不少于 10 帧、错误率 ≤2%，否则拒绝且不改 catalog
python -m tests.replay.prescreen --promote-audited --sample-size 24 --errors 0
```

注意：

- 语料与 catalog 都在被忽略的 `data/` 下；新克隆或新 worktree 没有语料时回放测试只会 skip，门禁会标明"覆盖不完整"，skip 不算通过。
- 门禁与钩子只做离线回归，不替代实机验收；发送、删除、时序、输入法仍需真机验证。

## 项目文档

- [BOSS 业务动作设计](docs/BOSS直聘_第二层业务动作_设计说明.md)：BOSS 页面动作的设计与范围。
- [BOSS 新职位批次实施计划](docs/BOSS直聘_新职位批次工作流_实施计划.md)：工作流合同、实现状态、实机证据和未完成项。
- [配置说明](config/AGENTS.md)：`.env` 配置项及校验约束。
- [开发效率复盘](docs/job-agent_开发效率_复盘.md)：七天提交规模、真机实验密度与耗时统计，根因分析与改进建议。
- [回放语料库实施计划](docs/job-agent_回放语料库_实施计划.md)：把真机取证帧变成离线语料的方案与实测记录；阶段 0–2 已实施（catalog 构建器、四域单帧断言、只读 ReplayDevice、视觉预筛与人工抽检），阶段 3 门槛不满足不实施、阶段 4 暂缓。
