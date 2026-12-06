# BOSS直聘_未读消息工作流_实施计划

> 更新于 2026-12-06。未读证据和持久化已有离线实现；LLM 交互模块、pydantic 合同、promptfoo 黄金集评估与执行前预检设计已确认（见第七、八、十六节）。回复策略细节和实机验收仍待完成。

## 一、目标与范围

在现有 D0–D3 设备层、BOSS B0/B2/B3 动作层和 SQLite 九表基础上，新增独立的 BOSS 未读 HR 消息工作流：

**未读用来发现会话，当前聊天历史用来判断回复，每次采集独立留存。** 以下约定为当前实施合同，后文注明日期的阶段记录保留当时实现和验收结果。

1. 从最新视口确定未读 HR 行，打开前持久化本次待采集目标。记录当前可见的定位信息；平台 ID、公司、职位及历史数据库匹配均可缺失。点击前重新定位唯一行，打开后核对当前聊天对象，有冲突时保留已取得的证据和原因。
2. 每次采集生成独立记录，保存采集时间、来源、按时间排序的全部可见消息（方向、类型、可见正文、页面时间、可用的平台标识）和读取范围。读取最新尾部并向前翻页到可证明的历史起点，跨过我方出站继续读取。历史不可加载、预算耗尽或跨屏无法可靠拼接时，保存已读内容，标明缺失边界；媒体仅记录能观察到的信息。
3. 上午读到 A，下午读到 A、手动回复 B 和新提问 C，数据库应留下两次采集，分别含 `[A]` 和 `[A,B,C]`。跨次重复允许保留，同一次采集恢复写入须幂等。可核验的既有会话或消息可关联；首次观测、缺公司或没有旧消息均可留存。不同访次不得仅凭姓名、公司、职位或相同正文强行合并。
4. 先保存本次历史，再从这份记录构造模型上下文，标明任何裁剪。最新有效对话已由我方回答时收尾；存在新的未答入站时结合当前双方对话判断。发送前重读尾部核验目标仍未变化，沿用原有授权、预留与 unknown 不重放规则。新的采集编号本身不产生新的发送资格。`--capture-only` 只采集并留存，不调用模型或发送。

验收用合成场景验证两次采集的独立查询、手动回复、跨越我方发言的历史翻页、首次遇到无公司 HR、部分采集、重复恢复及采集后尾部变化。未读入口只发现当前未读会话，普通列表补采已读会话另行设计。

“处理完”不等于“全部回复”：明确无需回复、需人工、附件请求、非文本消息和结果待核对须分别报告，不以角标消失作为完成依据。

### 1.1 建议首版范围

- 只处理 BOSS HR 未读消息，包含新招呼；系统通知、新职位通知、直播等非 HR 条目不进入回复流程。
- 支持读取、入站去重、意图判断、文本回复、人工待办和中断恢复。
- 对多条连续入站按同一未回复片段处理，避免对每个气泡分别回复。
- 使用手机当前证据判断事实，本地数据库用于持久记录、去重与恢复，不能覆盖手机事实。
- 单次有界运行，不引入定时器、心跳、worker 派发平台或跨设备并发。

### 1.2 本轮不自动包含的能力

已读会话变化同步、历史聊天补库、新职位批次、会话清理、自动发简历、交换微信/电话、自动安排面试不在建议首版中。附件和联系方式请求需要能识别并保留待办，不能装作已完成。

这些是范围建议，不是用户已决定的永久限制。若用户希望首版包含一次性动作，应先补第二层动作合同并调整阶段计划，不能只在工作流里直接点控件。

## 二、参考依据与取舍

参考根目录：`D:\0-development\works\android-job-application`。以下路径均相对此根目录；以当前代码和现行 Skill 为主要依据，历史设计仅作追溯。

| 参考位置 | 可借鉴内容 | 本项目处理方式 |
|---|---|---|
| `skills/handle-unread-hr-replies/SKILL.md` | 未读独立入口、程序推进、模型生成业务决定、按实际证据报告 | 保留职责分工，不移植完整心跳入口 |
| `scripts/hr/scan.py` | 发现、打开、采集契约、角标消耗后的 pending 恢复 | 用现有操作/决定表承接最小持久状态，不复制 Dispatch/租约体系 |
| `scripts/hr/contract.py` | 证据契约、最新入站、方向、上下文与裁剪说明 | 保留最新入站及未回复片段，裁剪与读取完整性分开表达 |
| `scripts/hr/policy.py`、`semantic.py` | 五类意图、结构化输出、事实边界、智能体披露 | 作为意图、子意图、事实投影和披露策略的依据；不替换新职位固定招呼 |
| `docs/AI回复事实清单.md`（本机、Git 忽略） | 「主题 / 已确认事实 / AI 处理」表，区分可直接回答、仅内部参考、转人工；指针型事实不可直接答 | 作为 `profile.local.json` 的导入源；不复制原文到仓库、日志、测试或提交信息 |
| `scripts/hr/semantic.py` 的 facts loader / `project_facts` | 只投影可直接回答事实；去重、指针跳过、条数/长度上限、sha256 revision、`fact_ids` 校验 | 复用为画像 schema 和事实引用校验；按本项目合同调整 |
| `golden-tests/intent/`、`golden-tests/reply/` | promptfoo 动态 rubric、独立评分 provider、双裁判、严格 JSON、离线校验 | 复用配置结构与断言分层；案例重新写为合成数据，不复制真实问答 |
| `data/jobs.sqlite3`、`data/hr-work/` | 入站正文、意图、草稿、人工待办及完整决策 JSON | 只读生成本地诊断语料；输出到忽略目录，不提交、不作为发布门槛 |
| `docs/个人事实问答接线_设计说明_20261127.md` | 事实投影、`fact_ids`、自然措辞 token 边界、失败码 | 作为画像引用和自动回复校验的设计依据 |
| `scripts/hr/apply.py` | 执行前重核证据、动作幂等、未知结果不重放 | 复用本项目 B2 发送；增加绑定入站的执行前校验 |
| `scripts/hr/store.py`、`scripts/hr/AGENTS.md` | 义务与已读分离、草稿与未知发送分离、恢复状态 | 优先复用九表，不能把待发送草稿混进待核实发送字段 |
| `docs/未读状态图像识别标定记录_20261116.md` | 空 badge 节点不证明已读；同屏截图的红点判据 | 参考方法，不直接使用旧设备像素阈值 |
| `docs/未读HR中断恢复与跨轮契约交接_设计说明.md` | 契约持久化、决策复用、未知动作保留 | 采用最小本地恢复，不引入跨轮交接平台 |
| `docs/求职心跳_已读同步方案_设计说明.md` | 现行已读只由有效预览内容变化触发；列表观测 UNVERIFIED | 已读同步后续单独设计，不恢复历史“首次见到就打开补库”逻辑 |

### 2.1 必须避免照搬的历史行为

1. 不按列表预览直接生成正式入站消息或意图。
2. 不把“今天/昨天”“首次见到”“待处理义务存在”当作自动巡游所有已读聊天的理由。
3. 不把参考项目两屏、300 秒、15 条等参数直接当成本项目需求。
4. 不因拒绝分类自动删除手机会话；清理是独立工作流。
5. 不把旧项目独有的进程围栏、派发租约、表结构和宿主恢复协议整体移植进来。

## 三、当前仓库能力核对

以下为源码静态核对，不是本轮实机结论；快速参考 Skill 的部分“B2 未实现”描述已落后于源码，实施以实际接口为准。

| 模块 | 已有能力 | 未读工作流缺口 |
|---|---|---|
| `actions/boss/actions.py` | `open_messages`、会话筛选/列表滚动/打开/读取、`send_text` | 缺独立未读编排，不能把动作存在视为业务闭环已完成 |
| `actions/boss/messages.py` | `ConversationSummary.unread: bool | None`、HR/系统分类、消息方向/载体、当前视口读取、发送核验 | badge 主要依赖 XML；空角标红点判定、真实尾部和跨屏上下文拼接需校准 |
| `ConversationView` | `read_scope`、`latest_tail_visible`、缺失/截断及重叠证据 | 当前读取是 `current_viewport`，不能直接声明聊天已读全 |
| `workflows/handlers.py` | `handle_unread_hr` 及异步入口接受外部决定后执行 | 不是从手机发现未读、采集证据、决策到回复的完整工作流 |
| `workflows/context.py`、`records.py` | 操作 ID、总预算、事务审计、会话复用、新职位记录 | 需提取可复用部分，并补未读发现、入站片段、恢复和回复记账 |
| `workflows/llm.py` | 校验现有配置并返回固定新职位招呼，无网络请求 | 不具备 HR 意图判断/按上下文生成回复的真实模型客户端 |
| `database/schema.sql` | 九表、会话最后入站/出站、待核实出站、通用决定与快照 | 无专用未读 pending、处理关闭、人工待办/草稿状态列；建议先用类型化决定记录承接 |
| `vw_pending_conversations` | 按入站创建时间与 `last_read_at`、待核实出站筛选 | 是本地视图，不等于手机未读；也不能完整表达已打开但尚未处理的义务 |
| `cli/commands/workflow.py` | `new-jobs` 专用路由 | 未读需要显式专用路由；通用分支不能冒充已接通的未读入口 |

### 3.1 实施前的数据前置检查

此前工作树回收可能影响被忽略的 `data/`。实施前只读核对 `.env` 指向的正式库、备份、已有会话键及未知动作，不能引用旧工作树的计数当作当前事实。

- 正式库路径、大小、表结构、`integrity_check`、业务表计数和未解决决定分别记录。
- 找不到旧库时，不静默新建空库并据此声称“没有历史、可以发送”；先报告数据缺口及对去重的影响。
- 不因本工作流开始而清理旧记录、重置已发送状态或绕过新职位遗留未知动作。

## 四、分层与改动位置

| 层 | 拟改文件 | 职责与边界 |
|---|---|---|
| 第三层编排 | 新增 `workflows/boss/unread_messages.py` | 推进未读扫描、采集、决定、执行与返回；不直接使用 ADB |
| 第三层语义 | 新增 `llm/`，保留并重构 `workflows/boss/hr_decision.py` | `llm/` 保存提示词、画像、pydantic 合同、JSON 客户端和共享预检；`hr_decision.py` 只做业务编排与策略，不操纵设备 |
| 黄金集评估 | 新增 `evals/promptfoo/`（开发期） | 用 promptfoo 和真实 `.env` 模型配置回归黄金集；不进入运行时，不阻断工作流 |
| 预检与 onboarding | 扩展 `doctor/`、`cli/` | 检查 LLM 配置、pydantic、提示词、画像和评估工具；`doctor fix` 只创建模板，不写真实资料 |
| 第三层记录 | 按需要扩展 `workflows/records.py` | 未读义务、契约/决定、动作意图及结果的事务写入和恢复查询 |
| 第二层动作 | 扩展 `actions/boss/messages.py` 与 facade | badge 证据、消息类型/方向、尾部与滚动证据；不判断 HR 业务意图 |
| CLI | 新增 `cli/commands/unread_messages.py`，修改 `cli/main.py`、`commands/workflow.py` | 配置、资源装配、专用路由和单行 JSON |
| 配置/数据库 | 仅在确认需要时修改 | 优先使用现有配置与九表；真实不足再设计最小迁移 |

复用 `BossActions.send_text` 的全文输入核验、已有草稿保全、单击发送、新增 outbound 核验及输入法恢复，不重写第二套发送器。保持新职位固定招呼与现有 CLI 行为不变。

新增文件及公共合同落地时，同步更新相应目录 `AGENTS.md`、`CLAUDE.md` 引用及第二层设计说明；本文阶段不创建这些代码占位文件。

## 五、工作流合同与主流程

### 5.1 入口建议

拟新增 Python 入口：`run_unread_message_batch`，接收已绑定 `BossActions`、共享 SQLite 连接、配置、总截止时间与本次授权上下文，返回结构化结果。最终签名在第一阶段定稿，不混用通用决定类型与数据库实体同名类型。

拟新增 CLI（**尚不存在，不可用于执行**）：

```powershell
python -m cli workflow unread-messages --serial SERIAL --max-seconds 600
```

- 名称、默认预算及回复授权的传入方式待评审；示例不表示“运行即已获发送授权”。
- 不套用职位的 `BATCH_SIZE=5`、日限或冷却；未读工作量与职位额度分开。
- 正常完成、暂停、参数及配置失败都输出单行 JSON；stdout 不输出聊天正文、密钥或模型原始响应。
- 不增加令牌、白名单或逐条人工审批。若计划增加额外授权开关、默认只读或数量限制，须按项目规则先申报并获用户同意，不能把参考项目参数直接变成新门槛。

### 5.2 主流程

本工作流只复用参考项目中与本需求直接相关的六段行为：消息页导航、定位未读会话、打开会话、保存聊天上下文、调用 LLM 判断意图、按判断回复后继续查找。**不移植参考项目完整心跳、已读同步、清理、派发/租约或跨轮调度流程。**

```mermaid
flowchart TD
    A([开始]) --> B[导航到 BOSS 消息列表]
    B --> C{消息列表到达并可读取？}
    C -- 否 --> X[停止并报告导航或读取失败]
    C -- 是 --> D[读取当前会话列表视口]
    D --> E{当前视口有明确未读 HR 会话？}
    E -- 是 --> F[从最新列表定位并打开该会话]
    E -- 否 --> U0[保留未确认行的观测，不据此宣称已读或已清空]
    U0 --> G{列表还有后续内容？}
    G -- 是 --> H[滚动列表并读取新视口]
    H --> D
    G -- 否 --> I([本轮扫描结束：报告已处理、待处理及未确认范围])

    F --> J{目标会话已打开且身份可核对？}
    J -- 否 --> Y[停止当前流程，保留未完成目标并报告]
    J -- 是 --> K[读取聊天内容并保存决策所需上下文]
    K --> L{上下文足以判断？}
    L -- 否 --> M[自动发送安全等待话术并登记人工待办]
    M --> AA[当前会话处理结束]
    L -- 是 --> N[将上下文交给 LLM 判断意图并生成结构化处理建议]
    N --> O{可自动回复或需要等待？}
    O -- 否 --> Q[登记人工待办或无需回复；不阻断后续会话]
    Q --> AA
    O -- 是 --> R[调用 B2 发送建议回复并核验结果]
    R --> S{发送结果已核验成功？}
    S -- 是 --> T[记录已确认回复]
    T --> AA
    S -- 否 --> U{明确未发送？}
    U -- 是 --> V[记录未发送及后续处理状态]
    V --> AA
    U -- 否 --> W[发送结果未知：保留现场，不重发]
    W --> Y[停止本轮并报告]

    AA --> P[返回消息列表并重新读取]
    P --> Z{已成功返回消息列表？}
    Z -- 否 --> Y
    Z -- 是 --> D
```

执行顺序：**打开未读会话后，先完成该会话的上下文处理，再返回消息列表。**上下文不足、LLM 无法给出可用决定、无需回复、待人工处理、或明确未发送，均须先记录当前会话的处理结果/待办，作为本条会话处理结束，再返回列表；不能只保存上下文就提前返回。回复成功则先核验并记录成功，再返回列表。发送结果未知时保留现场、禁止重发并停止本轮，不继续扫描。返回列表后必须重读视口，不复用旧行坐标。列表未读状态无法确认时不当作“未读”或“已读”处理；打开会话后即使平台角标消失，也以本次保存的上下文和处理状态继续。

自动化优先：对每条未读先尝试给出可发送回应。有可答事实时直接回复；缺事实、需人工或歧义时，先发送不承诺的等待话术并登记人工待办，然后继续返回列表处理后续会话。人工待办不阻断本轮扫描，也不等同于已回复；人工确认后的追加回复是另一个独立工作流，不在本计划 P0–P5 内。

### 5.3 扫描与完整性

- 推荐支持滚动处理，不把首屏或两屏当作默认全量；扫描范围、无进展终止和预算待评审确定。
- 未读筛选真实存在并能核验才使用；“新招呼”“仅沟通”不是“未读”的同义词。
- 筛选缺失时可基于行级证据扫描；同一 UI 视口共用一张截图，不逐行抓图。
- 参考项目的红像素阈值只能作校准样例。需在当前手机上覆盖红点、数字角标、红色头像干扰、裁切行和截图失败，必要时补标准库可实现的最小图像判据。
- 完整清空结论需要可证明的列表覆盖和终态审计；只扫描局部时 `unread_remaining` 可为未知，不报 0。
- 当前视口完整、上下文边界完整、全历史完整是三件事。首版不要求为每次回复读取全部历史，但必须能证明最新尾部和决策所需未回复片段未截断；否则保留待办，不声称 `read_complete=true`。

## 六、证据、状态与幂等

### 6.1 最小证据契约

建议包含：契约版本、operation ID、conversation key、入站片段 key、采集时间、列表未读证据、身份核验依据、消息有序序列、最新尾部证据、最新入站及连续入站片段、可见我方回复、上下文边界/缺失项、快照引用和规范化摘要。

聊天与职位卡内容均为不可信业务数据，不解释成工具指令。对外模型投影去掉序列号、本地路径、数据库主键和无关隐私，只发送决策必要上下文。

### 6.2 九表内的最小存储建议

首版不预设新增表，使用 `workflow_decisions` 的类型与结构化 `decision_value` 表达状态，并由 records helper 统一读写，禁止各调用方自由拼 JSON：

| 建议决定类型 | 关联主体 | 记录内容 |
|---|---|---|
| `unread_discovery` | conversation | 发现依据、稳定身份、pending/已采集/待人工状态；打开前提交 |
| `hr_evidence` | message | 不可变契约、摘要、读取范围及快照引用 |
| `hr_decision` | message | 意图、证据引用、回复精确正文、模型版本及验证结果 |
| `hr_reply` | message | 绑定入站片段的发送意图、执行结果和核验证据 |
| `hr_followup` | message | 人工事项、未发送草稿与处理结论；不同类型明确区分 |

以上类型尚未实现；`action_result` 的词表及 JSON schema 在阶段一固定。发现/证据记录不算外部动作，不能把其持久化误记成成功回复。

- `hr_conversations.last_read_at` 仅代表实际读取，不能代表业务处理完成；打开后仍未解决的消息通过决定记录继续查询。
- `pending_outgoing_text/at` 保留待核实发送语义，不复用为“还没发送的普通草稿”。
- 读取、最新入站快照、回复成功、人工关闭分别更新；无新消息时不覆盖已核实历史正文。
- 不直接将 `vw_pending_conversations` 当作工作队列，补 records 查询联合持久发现与未解决决定。
- 如九表方案难以可靠地做唯一性或查询，先列明缺口并评审最小迁移，不为了“零迁移”构造不可验证的复杂协议。

### 6.3 会话与消息身份

- 采集身份与跨次会话身份分开：每次独立采集均可落库；显式会话 ID 可用于跨次关联，没有可靠关联时保留独立观察。单次页面定位与发送核验仍须成立。
- 不强制要求 `job_id`；陌生 HR 可能没有已保存职位。同名多会话不得靠猜测合并。
- 有平台消息 ID 时优先使用。无 ID 时使用会话、可证时间锚、有序相邻消息与出现次数识别；同文消息不能只按正文哈希去重。
- 同文重复且无法区分时保留歧义，不声称它一定是旧消息或新消息。
- 首版按单设备单执行器串行；幂等查询与发送意图登记需在同一短事务中完成，不在 SQLite 事务内等待手机或模型。

### 6.4 中断恢复与发送结果

| 中断位置/结果 | 恢复原则 |
|---|---|
| pending 已提交，打开后契约尚未落库 | 即使角标消失，也按原身份定向恢复采集 |
| 契约已保存，尚无决定 | 复用契约；若现场出现新入站，旧契约标过期后重新采集 |
| 决定已保存，尚未执行 | 复用同一决定，执行前复核，不无条件重新生成不同回复 |
| 已登记发送在途，进程崩溃 | 视为需核对，不因未写成功就认定未发送 |
| `sent` 且本轮新增 outbound 已核验 | 保存成功后关闭该入站处理单元；重复运行不再发送 |
| 明确 `not_performed` | 保留未发事实；恢复须重验现场与原决定，不将其计入成功 |
| `unknown` 或副作用可能发生 | 保留现场、停止，不重发；事实核对不等于重新执行 |
| 已发送但返回列表失败 | 成功发送事实不回滚，下次只恢复导航/未完成工作 |
| 已发送但数据库结果写入失败 | 保留发送前意图与本地 trace，报告待核对，不能自动补发 |

现有 B2 在身份核验之后仍可能遇到新入站竞态。拟将目标入站/尾部摘要的复核接到最终发送点击前；若仍存在无法消除的时间窗口，必须写明限制，不能仅凭早先工作流层读取声称原子安全。

## 七、语义判断与回复策略（方向已确认，细节待实施）

### 7.1 推荐方向

参考项目由配置的业务 LLM 判断 HR 意图并生成回复，本项目沿用该分工，通过 7.4 的独立模块接入；不能调用现有 `compose_greeting` 假装已理解消息。

新职位固定招呼保持原样、继续零 LLM；未读回复是独立业务能力。用户已确认未读工作流使用真实 OpenAI 兼容业务 LLM，此前“不调用 LLM”的约定只用于新职位招呼，不扩展到未读工作流。

模型只给语义建议，不构成发送授权；实际执行仍由程序绑定证据、画像和授权后决定。

### 7.2 建议意图与处理表

| 意图 | 示例 | 建议处理 |
|---|---|---|
| `rejected` | 不合适、岗位关闭 | 记录明确终态；除 keeps_contact 外不发送；不删除会话 |
| `declined` | 用户明确不接受的条件 | 按已确认求职偏好判断，可发送礼貌收尾；不承诺 |
| `interested` | 正向招呼、询问情况、要简历/联系方式 | 有可答事实则自动回复；缺事实则发送等待话术并登记人工待办，不阻断后续 |
| `needs_human` | 薪资谈判、档期、面试承诺、敏感资料 | 自动发送不承诺的等待话术，登记原问题、证据和原因；不编造候选人答复，继续后续会话 |
| `uncertain` | 歧义、引用历史、媒体为主、上下文不足 | 自动发送等待话术，保留证据和人工待办；不装作理解，继续后续会话 |

自动化优先不等于替用户做承诺：`needs_human` 和 `uncertain` 的“先回复”只能是等待/确认话术，不得回答薪资、面试档期、offer、背调、证件、联系方式或任何未确认事实；等待话术也不构成对原问题的回答。人工待办只记录，不阻断后续会话；人工确认后的追加回复由另一个工作流负责，本轮不实现。

模型输出合同 v2 固定字段：`intent`、`response_mode`、`sub_intents`、`evidence`、`reply_text`、`human_reason`、`human_reason_codes`、`used_fact_keys`、`missing_fact_keys`；身份键、提示词版本和授权由程序绑定，不由模型生成。`response_mode` 取 `draft`、`none`、`human_review`、`intent_and_todo_only`。证据引用须能在目标入站中找到，输出合法性、事实依据和执行授权分别校验；JSON 合同和 pydantic 校验见 7.4，黄金集对齐见 7.5。

### 7.3 事实与身份

- 候选人经历、薪资、到岗时间、联系方式等只引用用户已确认且允许使用的事实，不从聊天里的对方陈述推导本人事实。
- 首次回复使用 `profile.local.json` 的 `identity.disclosure`，按“先答问题、再声明身份”的顺序；历史披露如何由证据确认在实施前定稿，不每条重复站点招呼。
- 不声称已发简历、已交换联系方式或已安排面试，除非对应动作实际核验成功。
- 不额外引入未经同意的岗位黑名单、行业过滤或强制每条人工确认；等待话术只用于不承诺的过渡，不是答案。
- HR 原文需要发送到配置的模型服务时，应在采用方案时明确告知数据范围；API 凭据、原文不进入普通日志。

### 7.4 模型交互模块、JSON 合同与 pydantic

提示词、真实画像、协议和业务策略分属不同文件，避免继续堆在 `hr_decision.py`：

```text
llm/
  AGENTS.md
  prompts/
    hr_decision/
      system.md              # 系统提示词正文，文件头记录 version
  profile/
    profile.example.json     # 合成模板，提交
    profile.local.json       # 真实画像，被现有 *.local.json 规则忽略
  schemas.py                 # pydantic 请求、输出、画像模型
  client.py                  # JSON 序列化、HTTP 传输、稳定错误码
  preflight.py               # doctor 与工作流共享的预检
```

- 程序与模型只通过 JSON 交互。请求包含 `contract_version`、`prompt_version`、`messages`、`read_scope`、`latest_tail_visible`、`missing_or_truncated`、`profile_revision`、`identity`、投影后的 `facts`、`disclosure_status`；响应为 7.2 的 v2 字段。
- 输出合同用 pydantic：`extra="forbid"`、严格类型、枚举、长度上限、列表去重。解析前仍用 `object_pairs_hook` 拒绝重复 JSON 键，避免 pydantic 的后值覆盖掩盖歧义。
- pydantic 只校验结构与类型。证据必须是消息原文子串、`used_fact_keys` 必须来自本次投影事实、附件/联系方式强制等待话术加人工待办、披露未知不生成事实草稿，仍在业务校验层完成。
- 校验失败只返回稳定错误码（如 `model_schema_invalid`、`model_enum_invalid`），不把 pydantic 异常正文、画像值或模型原文写入日志。
- 提示词文件版本变化必须重跑黄金集；决策审计记录提示词版本与哈希，不记录聊天正文。
- 画像 schema v2 使用事实条目，而不是裸键值对：

```json
{
  "schema_version": 1,
  "source": {"kind": "fact_list_markdown", "revision": 123},
  "identity": {"disclosure": "...", "first_reply_order": "answer_then_disclose"},
  "facts": [
    {
      "id": "expected_salary",
      "topic": "期望薪资",
      "text": "...",
      "handling": "answerable",
      "source_revision": 123
    }
  ]
}
```

- `handling` 取 `answerable`、`internal_only`、`needs_human`；只有 `answerable` 投影给模型。请求投影最多 40 条、总计 3000 字符，去重，单条不超过 2000 字符；指针型事实（“以简历为准”“见下方”等）不进入可答集合。
- `id` 唯一且稳定；模型输出的 `used_fact_keys` 必须是本次投影集合的子集；一条回复最多引用一条事实。允许自然措辞，但数字、年限、公司、项目、薪资等 token 必须能在所选事实原文中找到。
- 画像导入：doctor/代理从参考项目 `docs/AI回复事实清单.md` 解析「主题 / 已确认事实 / AI 处理」，写入本机 `llm/profile/profile.local.json`；只写忽略文件，不复制源文件，真实值不进入日志、测试或提交信息。技术栈等指针事实可从 `my_resume` 提取为具体事实，提取结果同样只落本机画像。
- 人工确认回填：确认后的答案写成新的 `answerable` 事实（带 `source=human_confirmed`、`verified_at`、`source_revision`），提升画像 revision；只记录 fact id 与哈希，不记录事实值。追加回复属于独立工作流，本轮只记录接口边界。
- 文件缺失或格式非法阻断未读工作流；文件存在但事实缺失时发送等待话术并登记人工待办，不生成事实回复草稿。真实联系方式不写入画像，只写状态。
- 画像隐私：`llm/profile/*.local.json` 与 `llm/profile/private/**` 已被 `.gitignore` 排除；doctor 预检在画像文件被 Git 跟踪或未被忽略时阻断并报告，不显示内容。真实问答诊断语料只写 `data/evals/`，同样不提交。
- pydantic 成为运行时依赖，新增 `requirements.txt`，并同步更新 `README.md`、根 `AGENTS.md` 的技术栈事实和 doctor 的依赖检查。

### 7.5 黄金集 promptfoo 评估

`evals/promptfoo/` 是开发期评估模块，不进入运行时，也不作为未读工作流的执行前置；promptfoo 或 Node 缺失时只报告跳过。

- 自定义 Python provider 调用生产适配器 `workflows.boss.hr_decision.decide_hr_intent`，复用真实提示词、JSON 合同、pydantic 校验和 `.env` 配置；不复制第二份提示词。
- 复用参考项目的 promptfoo 结构：独立 `prompt.txt`、`cases.js` 动态 rubric、`defaultTest.options.provider` + `rubricPrompt`、可选 dual-judge、`maxConcurrency: 1`、严格 JSON 和禁止代码围栏；不复制参考项目的真实案例。
- `tests/testdata/hr_reply_golden.json` 是合成门槛的唯一事实源，由生成脚本转成 promptfoo testcases；`required_semantic_checks` 和 `forbidden_semantic_checks` 通过独立 rubric 映射文件转成可读评审文本。
- 断言分三层：结构/枚举/证据/画像引用为硬门槛；`intent`、`response_mode`、`human_reason_codes` 逐案断言；质量语义用 `llm-rubric` 二次模型评审。
- `llm-rubric` 使用独立评分 provider；新增可选 `LLM_GRADER_BASE_URL`、`LLM_GRADER_MODEL`、`LLM_GRADER_API_KEY`，未配置时回退 `LLM_*` 并在报告中记录“同模型自评”限制。评分阈值默认 0.8。
- 评估门槛：结构、意图和证据 14/14；rubric 单次至少 12/14；连续 3 次不出现同一用例稳定失败。失败用例进入人工复核，不以一次全绿宣称语义正确。
- 评估语料分两套：提交的 14 例合成黄金集是唯一发布门槛；经显式 `--include-real`，本机导出器以 SQLite `mode=ro` 读取固定参考库和 `data/hr-work/*decision*.json`，把有可追溯锚点的真实消息写入忽略目录 `data/evals/reference-qa/`，只供非门槛本地诊断。决策文件若未带会话键，只在消息键唯一映射到来源会话时形成双键；歧义和未匹配均仅保留计数。草稿、计划发送、pending/discarded、执行结果、正文证据及证据不足分开处理；缺少明确出站消息键或正文时不推断发送内容，不按最后出站消息配对。画像不导入，历史读取完整性未知时明确标注；合成案例和本地语料都不得把 `profile.local.json` 的真实值写入提交内容。
- 关闭 promptfoo telemetry/sharing 和缓存，输出写入被忽略的 `data/evals/`，不保存真实聊天、画像值或 API 凭据；结果目录与真实语料均有 Git 忽略保护。
- 用 `package.json` + lock 固定 promptfoo 版本；运行命令、Node/npm 要求和结果字段在实施时补齐。
- 实施前先做最小 spike：确认测试 provider 与评分 provider 可分离、动态 rubric 可随 testcase 传入、`--no-cache` 与 `.env` 加载行为符合预期。spike 不通过时暂停 promptfoo 集成并重新评审 rubric 实现。

### 7.6 执行前预检与 onboarding

预检逻辑放在 `llm/preflight.py`，doctor 和工作流入口共同调用，避免两套规则：

| 检查 | 未读工作流 | 说明 |
|---|---|---|
| `.env` 存在且可解析 | 阻断 | 只报键名，不显示值 |
| `LLM_BASE_URL` / `LLM_MODEL` / `LLM_API_KEY` 非空 | 阻断 | 缺失时给出配置步骤 |
| pydantic 可导入且版本兼容 | 阻断 | 运行时依赖 |
| 提示词文件存在、非空、版本可读 | 阻断 | 缺文件属于配置错误 |
| `profile.local.json` 存在且通过 pydantic | 阻断 | 文件缺失或非法即阻断，不打开会话 |
| 画像文件未被 Git 跟踪且被忽略 | 阻断 | 个人隐私保护；只报路径和状态，不显示内容 |
| 画像 identity 和至少一条可答事实 | 不阻断 | 为空时所有问题走等待话术+人工待办 |
| 画像事实是否完整 | 不阻断 | 缺失事实发送等待话术并登记人工待办 |
| 数据库、ADB、设备、输入法 | 实机运行时阻断 | 沿用现有 doctor |
| promptfoo / Node | 不阻断 | 仅评估需要，缺失报 `SKIP` |
| LLM 连通性探针 | 默认关闭 | 显式 `--probe-llm` 才发起真实请求 |

- `python -m cli doctor check` 默认包含上述工作流专用检查，新环境可直接看到缺项；`doctor check --workflow unread-messages` 给出该工作流的阻断结论。
- 阻断按工作流生效：`new-jobs` 是零 LLM，不因 LLM 或画像缺失被阻断；未读工作流在设备动作前停止并输出单行 JSON。
- `python -m cli doctor fix --workflow unread-messages` 只做安全初始化：从 `.env.example` 创建 `.env`、从 `profile.example.json` 创建空的 `profile.local.json`、创建提示词和评估目录。不覆盖已有文件、不填真实资料、不伪造 API key、不自动调用模型。
- onboarding 第一版不新增交互式 CLI 向导：先运行 doctor，由协调端把缺项翻译成可执行步骤；用户确认 API 配置和画像事实后，再由协调端写入 `profile.local.json` 并复跑 doctor 与 promptfoo smoke。设备授权、BOSS 安装和输入法仍由用户手动完成。
- 画像隐私：预检检查 `profile.local.json` 未被 Git 跟踪且被忽略；被跟踪或未忽略时阻断并报告，不显示内容。真实问答语料只写 `data/evals/`，同样不进入 Git。

### 7.7 自动化优先、等待话术与人工待办（本轮只记录，不实现追加回复）

- 每条未读先尝试回复：有可答事实则自动回复；缺事实、需人工或歧义则自动发送等待话术并登记人工待办，不因单条待办停止扫描。
- 等待话术独立于决策正文：`holding_message` 使用单独 prompt 和严格 JSON `{text}`，不超过 120 字，必须包含身份披露；不得包含联系方式、薪资、面试时间、时间承诺、雇佣结果或“已发送/已确认”等结果断言。可用模型生成；生成或校验失败时回退固定安全模板并记录 fallback。每个入站最多一次等待话术，不重复发送。
- 人工待办保存原问题、消息键与证据、意图/子意图、原因码、可选建议草稿和 pending 状态；不关闭入站、不算已回复、不阻断其他会话。优先用 `workflow_decisions` 的 `hr_followup` 类型或等价类型承载，不新增表。
- 人工确认回填：确认或修改后的答案写入画像事实（`source=human_confirmed`、`verified_at`、`handling=answerable`），提升画像 revision；只审计 fact id 和哈希，不记录事实值。
- 人工确认后的追加回复是独立工作流，本轮不实现；本轮只保留待办、建议草稿和画像回填接口。
- 硬边界：等待话术不是答案；不得替用户承诺薪资、面试、offer、背调、证件、联系方式或任何未确认事实；发送结果 unknown 仍保留现场、禁止重发并停止本轮。
- 计数新增 `holding_sent`、`human_tasks_created`、`human_tasks_pending`；`profile_updates` 由独立工作流产生，本轮只记录接口。

## 八、输出与计数

建议返回字段：`workflow`、`operation_id`、`status`、`reason`、`scan_scope`、`filter_capability`、`counts`、`unread_remaining`、`unresolved_pending`、`needs_human`、`input_method_restore`、`final_page`、`evidence_refs`。

`counts` 至少区分：发现未读会话、实际打开、证据已保存、已决定、已确认回复、无需回复、人工待办、等待话术已发送、人工待办新增/待处理、重复跳过、非 HR 跳过与结果待核对。计数按明确实体去重，不混算会话数、消息数和点击数。

- `completed`：本次声明范围内流程正常收尾，不代表所有会话已回复；待人工确认的会话可以计入 completed，但必须单独报告数量。
- `partial`：预算或扫描范围结束，仍有未覆盖内容或未完成的等待/发送，原因明确。
- `paused`：设备/页面/持久化异常或未知动作需核对，保留现场；普通人工待办不导致 paused。
- `failed`：参数、配置或启动失败，明确是否曾发生外部副作用。

剩余数不可证明时返回未知并说明范围；系统通知角标不计 HR 未读剩余。模型调用成功、列表角标消失和决定已保存都不增加“已回复”。最终状态及退出码在 CLI 合同阶段统一。

## 九、分阶段实施与验收

| 阶段 | 交付内容 | 实机验收点 |
|---|---|---|
| P0 合同与基线 | 确认第十二节事项；核对数据与未知动作；固定状态、键、输出合同 v2、pydantic 合同和预检接口 | 经用户允许进行只读基线核对，旧库与旧未知状态不被改写 |
| P1 发现与恢复 | 未读三态/筛选能力、候选 pending、身份定位、列表审计 | 真未读/已读/系统通知分类；打开后中断，角标消失仍可找回 |
| P2 聊天采集与持久化 | 最新尾部、跨屏上下文、消息方向/类型、契约与去重 | 连续入站、我方尾部、系统提示、媒体和同文重复；不假报读全 |
| P3 语义与待办 | `llm/` 提示词/画像模块、pydantic 合同、JSON 客户端、等待话术、人工待办、promptfoo 黄金集评估、决定复用 | 经授权用真实模型跑黄金集；结构/意图 14/14、rubric 达标；等待话术不越界；正文未经允许不发送 |
| P4 单条回复闭环 | 授权传入、执行前新鲜度校验、事实回复或等待话术、B2 发送、结果记账、恢复 | 一条真实回复或等待话术新增 outbound 一条；人工待办已登记；再次运行零重复发送 |
| P5 多会话完整闭环 | 返回列表、候选重定位、预算停止、人工待办不阻断、最终审计与报告 | 混合多会话持续处理，事实回复与等待话术都核验，人工待办不丢失，unknown 正确停止 |

本计划不包含“人工确认后的追加回复”工作流；该工作流消费本计划的待办、建议草稿和回填后的画像事实，另行设计。

每阶段先报告实际实机结果、失败项和未测项；用户表示可继续才进入下一阶段，不增加固定口令审批。代码可按依赖推进，但手机操作串行，使用手机前先通知并取得本轮确认。

## 十、验证矩阵

### 10.1 开发期离线验证

复用现有测试体系；修改动作行为优先扩展 `tests/test_boss_messages.py` 等既有测试。`llm/` 的 pydantic schema、画像和预检属于核心模块，单测放 `tests/`；未读工作流的端到端检查仍按项目约定放在忽略的本机临时目录或 `D:\Temp\opencode`，不提交新的工作流测试文件。

必须覆盖的独立业务边界：

1. 真未读/已读/unknown；空 badge、红色头像、筛选缺失、无变化滚动和局部覆盖不能假报清空。
2. HR 与系统通知混合；新招呼无职位关联；同名/同公司多会话歧义。
3. pending 提交后、打开后、契约后、决定后和发送在途的崩溃恢复。
4. 多条连续入站、最新我方、尾随系统提示、非文本入站、裁切残片、上下文拼接失败。
5. 同文旧消息与真实新同文；没有稳定 ID/时间锚时保持歧义。
6. 模型超时/非法输出/错误证据引用/缺失个人事实；失败不生成已发送记录。
7. 发送前新入站、本人手动回复、陌生草稿、同一入站重复执行均不误发。
8. 单次发送核验、发送 unknown 零重发、成功后返回失败不丢成功事实、结果写库失败保留在途意图。
9. 人工待办继续下一会话、预算到期保留义务、输入法恢复失败单独报告。
10. 新职位固定招呼、日限/冷却、doctor 和既有 CLI 行为不回归。
11. pydantic 合同：额外字段、非法枚举、超长文本、重复 JSON 键、空证据和缺失事实分别返回稳定错误码或合法的“等待话术+待办”，不泄漏正文或画像值。
12. 画像：文件缺失、格式非法、事实缺失、空值和未知键分别报告；真实资料不进入日志、评估或 Git。
13. promptfoo：14 个合成案例的结构、枚举、证据和 rubric 断言；评分 provider 与测试 provider 分离；缓存和 telemetry 关闭，输出在忽略目录。
14. 预检：未读工作流在设备动作前阻断缺失配置；`new-jobs` 不因 LLM 或画像缺失被阻断；`doctor fix` 不覆盖、不伪造资料。
15. 自动化优先：可答事实自动回复；缺事实、需人工或歧义发送等待话术并登记待办；待办不阻断后续会话。
16. 等待话术：不超过 120 字、包含身份披露、无联系方式/薪资/面试/时间/结果断言；生成失败回退固定模板；同一入站不重复。
17. 画像：事实条目 schema、`handling`、投影上限/去重/指针跳过、fact id 引用和 revision；真实值不出现在日志、测试或提交内容。
18. 真实问答诊断语料：从参考库和 `hr-work` 只读生成到 `data/evals/`；不提交、不作为门槛；合成门槛仍使用黄金集。
19. 人工确认回填：确认答案写为 `answerable` 事实并提升 revision；追加回复不在本计划执行。
20. 隐私保护：`profile.local.json` 被 Git 跟踪或未被忽略时预检阻断；测试和评估不得读取真实画像素材作为提交门槛。

后续实施时运行 `python -m unittest discover -s tests -v`，报告实际测试方法数与参数场景数，不照搬历史 180/183 等数量。

### 10.2 实机验收证据

- 每次运行保存唯一 operation、时间、脱敏配置摘要、前后数据库计数、关键决定与 trace 关联。
- 异常先使用现有只读 doctor，并留存截图、XML、前台包名/Activity；先视觉查看截图，再交叉核对结构。
- 最少实测：一个事实文本回复、一个无需回复、一个需人工并发送等待话术、多个会话连续返回与处理、一次角标消耗后的恢复、一次成功后再次运行不重发。
- 不为制造故障发送测试垃圾消息或故意重复点击；真实没有遇到的未知/断连等场景列为离线覆盖与实机未测。
- 只有完整实机证据闭环后，才可宣称对应阶段或整体工作流通过；离线全绿不能替代。

## 十一、风险、发布与回滚

| 风险 | 应对 |
|---|---|
| 打开即消耗角标，进程中断后遗漏 | 打开前持久 pending；恢复不依赖角标仍存在 |
| XML 无法表达红点，错把 unknown 当已读 | 三态、同屏截图校准、明确扫描完整性 |
| 当前视口误作完整历史，方向或卡片误判 | 最新尾部与上下文边界独立验证；候选不污染正式消息 |
| 同文重复或同名会话导致错去重/错发 | 稳定身份、有序上下文与出现次数；歧义明确保留 |
| 模型编造事实或执行越权 | 事实来源、pydantic 合同、提示词版本与程序执行分离；黄金集和 rubric 评估后再定稿策略 |
| 等待话术被误当答案或越界承诺 | 独立 `{text}` 合同、长度和敏感词校验、固定模板回退；不把等待话术记为已回复 |
| 真实画像或问答泄露到 Git/日志/评估 | 本机忽略文件、预检检查跟踪状态、日志只记 id/哈希；真实语料只写 `data/evals/` |
| 人工待办堆积或重复回复 | 每个入站最多一次等待话术；待办不阻断后续；追加回复由独立工作流按待办状态执行 |
| 发送后写库失败或现场变动 | 发送前意图、点击前复核、真实 trace 保全；未知不重发 |
| 被回收工作树的忽略数据丢失 | 先核对正式库、备份和证据路径，不能靠代码恢复业务事实 |

发布采用独立 `unread-messages` 路由，不替换 `new-jobs`。实施前备份正式 SQLite，记录代码版本及证据路径；如有迁移，先在备份副本验证。

回滚只撤销本次代码接入，不删除历史会话、入站、决定、待办和发送事实。代码回滚无法撤回已发消息；不得恢复旧库覆盖新发送记录制造重发风险。忽略的数据库及证据目录不可随工作树强制回收丢弃，应先保存到稳定位置。

## 十二、已确认事项与仍待确认事项

### 12.1 已确认

1. 未读 HR 的意图由用户配置的真实 OpenAI 兼容业务 LLM 判断；模型可参考 HR 提问及用户确认的 profile 资料形成回复建议。新职位固定招呼保持零 LLM。
2. LLM 配置由消费方主工作区根目录 `.env` 提供并由用户填写。
3. 每轮通过显式 CLI 授权允许程序批量发送符合当前策略的文本回复，不逐条审批；CLI 参数名、审计字段尚待接口合同落实。
4. 按列表顺序滚动扫描至可证明结束或总预算 600 秒到期；预算耗尽报告 `partial`，不套用新职位批次数量。
5. 仅使用用户明确配置并确认的 profile 事实。`profile.local.json` 缺失或非法时阻断未读工作流；文件存在但所需事实缺失时，发送等待话术并登记资料配置待办，不生成事实回复草稿。
6. 首次回复应披露求职智能体代聊身份。当前会话无法证明历史披露状态时，不把未知状态伪装为已披露。
7. 首版目标包含附件/联系方式等一次性动作，但尚未确定动作合同、具体字段、资料来源与操作语义；在这些合同未补齐前黄金集只把它们列为讨论项，不作为可执行功能。
8. 九表优先方案：以 `hr_messages.message_key` 锚定入站消息，使用 `workflow_decisions` 记录 `hr_decision` 与 `hr_reply`；未核验 outbound 不写正式消息表。单设备单执行器；`inflight`/`unknown` 跨 operation 保留，不自动重发，数据库事务不跨模型或设备调用。
9. pydantic 作为运行时依赖引入；新增 `requirements.txt`，并同步更新 `README.md` 和根 `AGENTS.md` 的技术栈事实。
10. 提示词和真实画像分别放在 `llm/prompts/` 和 `llm/profile/`；`profile.example.json` 提交，`profile.local.json` 由现有 `*.local.json` 规则忽略。
11. 程序与模型只通过 JSON 交互；输出用 pydantic 校验，重复 JSON 键、额外字段、非法枚举和超长内容拒绝。
12. promptfoo 作为开发期评估工具，使用真实 `.env` 模型配置和合成黄金集；`llm-rubric` 使用独立评分 provider，未配置 `LLM_GRADER_*` 时回退 `LLM_*` 并记录自评限制，阈值默认 0.8。
13. `profile.local.json` 缺失或非法时阻断未读工作流；文件存在但事实缺失时发送等待话术并登记人工待办，不生成事实回复草稿，也不阻断后续。
14. 画像允许新增事实条目，不要求预先枚举键；doctor 只提示扩展；真实联系方式不写入画像，只写状态。
15. doctor 默认包含工作流专用检查；阻断按工作流生效，`new-jobs` 不受 LLM 或画像缺失影响；`doctor fix --workflow unread-messages` 只创建模板。
16. onboarding 第一版为 doctor 模板加代理问答，不新增交互式 CLI 向导；代理在用户确认后写 `profile.local.json`。
17. 黄金集评估门槛：结构和意图 14/14；rubric 单次至少 12/14，连续 3 次无同一用例稳定失败；失败进入人工复核。
18. 当前 P2/P3 草案已提交为基线 `4b0e32d`，后续 LLM 模块重构在该基线上进行。
19. 画像 schema v2 使用事实条目和 `handling`，只投影 `answerable`；支持稳定 fact id、source revision、去重、指针跳过和条数/长度上限。
20. 从参考项目 `docs/AI回复事实清单.md` 导入画像到本机 `profile.local.json`；真实值不进入 Git、日志、测试、评估输出或提交信息。
21. 参考库 `data/jobs.sqlite3` 和 `data/hr-work/` 只读生成真实问答诊断语料，写入 `data/evals/`；不提交、不作为发布门槛。
22. 首次回复身份声明使用参考项目已有措辞，存入 `profile.local.json` 的 `identity`，由程序注入 JSON 请求。
23. 技术栈等指针事实从 `my_resume` 提取为具体事实，提取结果只落本机画像。
24. 自动化优先：先回复 HR（可答事实或等待话术），再整理人工待办；待办不阻断后续会话。
25. 人工确认后的答案回填画像；追加回复是独立工作流，本计划不实现。
26. promptfoo 复用参考项目的独立评分 provider、动态 rubric、双裁判和严格 JSON 结构。

### 12.2 仍待确认

1. 已配置 profile 时，各意图对应回复、无需回复、人工待办的具体策略；HR 拒绝后是否回复、候选人拒绝后如何收尾。
2. 回复语气、长度、礼貌程度、是否先问澄清问题及措辞质量评价规则。
3. profile 第一版字段之外的扩展键、字段过期语义，以及求职者资料如何审核/更新；未知键已允许，首次配置入口为 doctor 加代理问答。
4. 历史披露如何由证据确认，以及何时可基于确认状态继续草拟；首次措辞已确认使用 `profile.local.json` 的 `identity.disclosure`。
5. 附件简历、联系方式交换所需素材、字段与第二层动作合同。
6. 单执行器约束及 operation/decision 记录保留策略；若要求多执行器并发或清理历史，需重新评估数据库约束/迁移。
7. promptfoo spike 若证明测试 provider 与评分 provider 无法分离，需要重新选择 rubric 实现。
8. `LLM_GRADER_*` 的长期模型选择；回退主模型只作为过渡方案。
9. 等待话术默认采用模型生成加固定安全模板回退；是否长期保留模型生成、去重和发送频率仍需定稿。
10. 人工待办的确认入口、修改权限、画像回填审核和冲突处理；本轮只记录接口。
11. 哪些问题允许自动事实回复、哪些必须等待话术的具体清单，尤其是地点、薪资、到岗、面试和简历范围。
12. `my_resume` 提取的字段、简历版本失效和事实更新策略。
13. 人工确认后的追加回复工作流设计；本轮不实现。

## 十三、P0/P1 离线交付记录

- P0 以 `hr_messages.message_key` 作为入站片段锚点，现有九表内存探针覆盖草稿不计 outbound、`inflight`/`unknown` 跨 operation 不重放以及核验成功只记一条 outbound。探针不是生产恢复/并发保证，也没有模拟真实崩溃或设备交互。
- P1 已在 `actions/boss/messages.py` 暴露 unread 三态和 XML 证据来源、行分类/定位依据、列表视口内容变化与身份重叠；边界仅由明确 XML 证据标记，无进展或局部视口不能推断列表完成。尚未设备校准。
- Records helper 位于 `workflows/records.py`，提供 unread pending、证据、决定、发送预留和结果记账；内存 schema 临时检查 9 个方法、15 个行为场景通过。生产端到端集成尚未完成。
- P1 相关既有 `tests.test_boss_messages` 为 29 个方法通过；整个既有测试套件 `python -m unittest discover -s tests -v` 为 182 个方法通过。以上均为离线证据，不替代实机验收。
- 当前 `.env` 指向的正式数据库 `data/job_agent.sqlite3` 不存在，历史会话与未知发送未能核实。找到或恢复正式库之前，不得据此断言无历史状态；不创建空正式库冒充基线。

## 十四、HR 回复黄金数据集（2026-12-06）

`tests/testdata/hr_reply_golden.json` 是经用户授权长期维护的纯合成案例数据例外。文件仅含虚构消息与虚构 profile，不含真实聊天、个人资料、凭据或 `data/` 内容；可执行工作流检查仍留在临时本地脚本。

目前包含 14 个唯一案例、20 个覆盖标签：HR 拒绝与候选人拒绝区分、资料已配置/未配置的个人事实提问、岗位信息提问、多意图、面试/薪资边界、附件/联系方式请求、披露状态未知、相同正文歧义、提示注入、仅媒体和上下文不足。案例记录 `intent`、消息证据键、profile 状态、披露状态、允许/禁止语义断言及待讨论决策。

用户确认的未配置 profile 合同由黄金案例明确要求 `intent_and_todo_only`、`draft_allowed=false`。已配置 profile 的具体回复策略和措辞标准仍待讨论；`decision_pending` 不构成业务答案。

临时校验命令：`python D:\Temp\opencode\validate_hr_reply_golden.py`。该脚本检查 JSON、14 个唯一案例、20 个覆盖标签及未配置 profile 禁止草稿边界；本次输出 `PASS: 14 unique synthetic cases; 20 coverage tags; all unconfigured profiles forbid drafts`。这只证明数据结构和明确边界，不证明 LLM 质量、生产集成或实机流程。

## 十五、当前阶段结论

P0–P3 所需合同、`llm/` Pydantic/JSON 客户端、共享预检、未读证据采集和 HR 决策适配已实现；本任务补齐 CLI、九表待办和 P4/P5 离线编排。已配置画像的具体回复策略与措辞仍待讨论，黄金集尚未用真实模型评估；正式业务库基线、未读工作流实机验收仍未完成，本项目不宣称 P4/P5 或整体通过。

### P2 单会话采集与恢复（2026-12-06）

`workflows/boss/unread_capture.py` 从已确认未读的 HR 列表行持久化身份和发现依据后打开聊天。采集以可证明的最新尾部为起点，向前拼接有唯一有序重叠的视口，直至我方消息或明确的历史起点。连续入站锚点及视口契约在同一事务落库。`already_answered` 表示可证明的我方尾部，`needs_review` 保存不完整或有歧义的证据供后续处理。设备失败或预算耗尽时保留 pending。恢复当前聊天先核身；从列表恢复按原身份定位，无需再次观察角标。

临时检查 `python D:\Temp\opencode\check_unread_p2.py` 在临时文件库中验证进程退出后重连、已打开聊天零重复打开、第二条入站写入失败整段回滚，以及恢复出两个不同的同文消息锚点。另覆盖七组视口输入，完整性检查返回 `ok`。本阶段尚待实机验证最新尾部、跨屏重叠、角标消失后的定向恢复。未读批次 CLI 与决策集成已离线完成，见第十七节。

## 十六、LLM 交互、promptfoo 评估与预检设计确认（2026-12-06）

本轮确认以下设计与默认值，作为后续实现合同：

- 输出合同升级为 v2，新增 `response_mode` 和 `human_reason_codes`；资料缺失但文件存在时发送等待话术并登记待办，仅媒体等确实没有文本证据的 `uncertain` 允许空证据。
- 新增 `llm/` 模块：`prompts/` 保存提示词，`profile/` 保存画像模板与本地真实画像，`schemas.py` 用 pydantic 校验请求/输出/画像，`client.py` 负责 JSON 传输，`preflight.py` 供 doctor 和工作流共用。
- 画像 schema v2 使用事实条目和 `handling`；从参考项目 `docs/AI回复事实清单.md` 导入本机 `profile.local.json`，技术栈等指针事实从 `my_resume` 提取；真实值只在本机，不进入 Git、日志、测试或评估输出。
- pydantic 成为运行时依赖；实现时新增 `requirements.txt` 并更新 `README.md`、根 `AGENTS.md` 和 doctor 依赖检查。
- promptfoo 放在 `evals/promptfoo/`，复用参考项目的独立评分 provider、动态 rubric、双裁判和严格 JSON 结构；合成黄金集是发布门槛，参考库/`hr-work` 真实问答只生成本地诊断语料。
- 自动化优先：有可答事实自动回复；缺事实、需人工或歧义发送等待话术并登记人工待办；待办不阻断后续会话。等待话术有独立 `{text}` 合同和硬边界。
- 人工确认后的答案回填画像；追加回复是独立工作流，本计划只保留待办、建议草稿和回填接口。
- `profile.local.json` 缺失或非法时阻断未读工作流；`new-jobs` 不受影响；doctor 默认包含工作流专用检查，`doctor fix --workflow unread-messages` 只创建模板。
- onboarding 第一版为 doctor 加代理问答，不新增交互式 CLI 向导；画像文件被 Git 跟踪或未被忽略时预检阻断。

实现前必须解决的黄金集与现有适配器差异：缺失事实当前被当作错误、空证据当前被拒绝、`human_reason` 没有结构化码、`response_mode` 尚未区分“仅意图+待办”和“人工复核”。这些差异纳入 P3，不能通过 promptfoo 评估后仍保留。

当前状态：`llm/` 模块、doctor/工作流共享预检、语义适配器与未读 CLI 已离线实现；真实画像导入与实机阶段仍待用户按项目约定推进。未进行真实模型调用、设备操作或消息发送，不宣称任何阶段或整体工作流通过。P2/P3 草案基线为 `4b0e32d`。

### Doctor 共享预检与 onboarding（2026-12-06）

落实 7.6 的 doctor 部分：`doctor check` 默认展示 `workflow.unread_messages`，可用 `--workflow unread-messages` 标记目标；doctor 与工作流集成方共用 `llm.preflight.check_llm_preflight()`。check/fix 从当前项目根加载 `.env`，避免此前 CLI 入口先读取默认仓库 `.env` 导致临时项目预检失败；Pydantic 缺失时仍输出 doctor JSON。`doctor fix --workflow unread-messages` 只创建缺失 `.env`、空 `facts` 的本机画像模板及缺失的提示词/评估目录，不覆盖已有文件、不写入业务事实，不初始化数据库、不操作 ADB。按需导入 CLI 命令和工作流包接口，隔离未读 HR 的 Pydantic 导入，使 `new-jobs` 在缺少该依赖时仍可启动并在设备/数据库初始化前报告自己的配置问题。

临时隔离项目的真实命令复跑脚本：`python D:\Temp\job-agent-doctor-preflight-62qk9va0\verify_doctor_preflight.py`。脚本每次从当前工作树重建合成项目副本，覆盖缺配置、首次/二次 fix、有效 LLM 配置与空事实画像、默认 doctor check、画像缺失、用 `python -S` 模拟无 Pydantic 的 check/fix，以及无 site-packages 时 `new-jobs` 的配置隔离和未创建数据库。所有用例断言通过；临时环境其它常规项缺 ADB、IME、数据库文件，因此整体 doctor 退出码为 2，即使未读预检已通过。另执行 `python -m unittest discover -s tests -v`，186 项通过；无真实设备、模型、数据库或真实画像操作。本记录只确认 doctor/onboarding 的离线集成，不表示未读工作流阶段或实机验收通过。

### Doctor 7.6 CLI 缺陷修复与可选检查（2026-12-06）

补齐正常 `.env` 入口：`ADB_KEYBOARD_PACKAGE` 映射到默认输入法包检查，通过设备注册列表确认唯一组件可供工作流临时选择；不要求更改设备默认输入法。显式 `ime_component` 仍核对当前默认组件。`ADB_PATH` 命令名按 PATH 查找，绝对路径直接使用，项目相对路径按所选项目根目录解析，并由 check/fix 共用。配置加载器接受计划中的可选 `LLM_GRADER_BASE_URL`、`LLM_GRADER_MODEL`、`LLM_GRADER_API_KEY`，默认空值供评估端回退主模型。普通 doctor 报告补入 Node 与 promptfoo 的非阻断可用性状态；`--probe-llm` 仅用于 check，且仅以固定合成 JSON 请求验证模型，默认不产生请求。工作流集成方继续共用 `llm.preflight.check_llm_preflight()`。

可复跑验证命令：`python D:\Temp\verify_doctor_cli_synthetic.py`；脚本从当前工作树建立临时副本（排除 `.env`、`data/`、真实画像与私有目录），以模拟 ADB 命令和仅监听本机的合成 HTTP 模型调用实际 CLI。最新证据 `D:\Temp\job-agent-doctor-cli-gau40s6d\verification.json` 覆盖缺配置、两次 fix 幂等、模板空 facts、不创建正式数据库、有效空画像、普通/工作流 check、相对 ADB 路径、默认零请求、显式单次合成探针、缺画像阻断、无 Pydantic 的 doctor 报告与 new-jobs 配置隔离。全套 `python -m unittest discover -s tests -v`：196 项通过。该验证未访问真实设备或外部模型，不读取主树 `.env`、画像或数据库，也不宣称实机工作流通过。

## 十七、未读 CLI 与 P4/P5 离线闭环（2026-12-06）

新增正常入口 `python -m cli workflow unread-messages --serial SERIAL [--max-seconds 600] [--authorize-replies]`。共享 `check_llm_preflight()` 在 SQLite 打开、设备构造和任何设备动作之前运行；失败只输出脱敏单行 JSON。`new-jobs` 路由不导入未读/Pydantic 运行栈，已有行为保持隔离。默认不授权发送，但仍可打开设备、扫描列表、读取聊天、调用配置模型、落库决定及人工待办；只有 `--authorize-replies` 授权本次批量文本发送，不逐条询问。

工作流按 BOSS 消息列表显式边界从顶部滚动至可证明底部，逐个处理 HR 未读行，打开后先保存 pending 身份，再采集证据；每次返回列表后重新读取，不复用行位置。中断时 pending discovery 保留捕获契约，后续运行按原身份恢复；`inflight/unknown` 回复或 unknown discovery 在设备动作前阻断，绝不重放。四种生产 `response_mode` 为 `draft`、`none`、`human_review`、`intent_and_todo_only`；`decision_pending` 只建待办、不授权发送。待办按 message key 幂等持久化，不阻止继续下一会话。等待话术与事实草稿在发送前均重新读取聊天并核验目标入站仍是唯一最新未回复消息，再使用既有 B2 一次发送；只有 B2 报告唯一新增 outbound 时，正式 `hr_messages` 与 sent 决定才在同一事务写入。相同文本的不同入站消息各自独立去重。

发送前工作流新鲜度读取与 B2 内部最终点击之间仍有 UI 变化窗口；当前 B2 不接收入站消息锚点作为点击前原子条件。离线桩验证不能证明该时间窗口的真实页面竞争行为，需实机阶段评估并如实保留。

本任务的临时合成 CLI→workflow→B2 接口测试保存在忽略的 `data/tmp_checks/test_unread_cli_workflow.py`，9 个测试方法、15 个方法/参数场景通过，覆盖未授权不发送、pending 掉线续接后授权单发、未知发送二次执行零重发、配置及共享预检失败前无 DB/设备创建、缺失/无效业务库单行失败且不创建文件或设备、多会话中待办不阻断、四种生产模式及 `decision_pending` 不发送、真实决策适配器合成 transport 贯通、outbound 写入后事务故障回滚并保留发送预留。命令：`python -m unittest data.tmp_checks.test_unread_cli_workflow -v`。全套 `python -m unittest discover -s tests -v`：196 项通过。未读取真实画像、主树隐私数据或正式业务库；未调用真实模型/手机/ADB，不发送真实消息。P4/P5 离线实现完成，所有实机验收点、真实模型语义质量、设备断连/时序及真实业务库状态仍未测，不宣称阶段或整体通过。

2026-12-06 修正未读 CLI 的业务库启动：经 `open_db(initialize=False, create=False)` 仅打开既有 SQLite 文件，并在构造设备前执行完整性快检和九表存在性校验。缺失文件使用 SQLite `mode=rw` 失败而不会创建文件；空库、损坏库或缺表库以脱敏单行 JSON 失败，设备构造与发送调用为零。显式初始化入口 `scripts/init_database.py` 继续使用原有默认建库行为。临时回归9个方法、15个方法/参数场景通过，全套196项通过；仅合成 SQLite 与桩设备，无主树业务库、真实设备或模型操作。

## 十八、HR 语义正式评估与未读 CLI 合并复核（2026-12-06）

语义三轮评估的脱敏结果索引为 `data/evals/unread-semantic-fixes-20261206/formal-20261206T032742Z/summary.json`，逐轮汇总在对应 `round-1/summary.json` 至 `round-3/summary.json`。目录位于主树忽略的 `data/evals/`；原始合成请求和模型回答只留在该目录，不进入提交。评估使用的提示词版本为 `hr_decision_v2_20261206_5`，黄金数据版本为 `hr_decision_golden_20261206_2`。复核 42 个决策响应均记录相同提示词版本与 SHA-256；三轮生成的 14 个合成请求和逐案 rubric 与该黄金数据、当前 rubric 逐项一致。生产适配器、提示词、黄金数据、正式 runner、决策/评分 provider 与本轮评估代码快照一致；评估所用主树 `.env` 自评估后未变更。

三轮每轮 14/14 案例通过结构、意图、证据等全部硬断言（153/153）；rubric 分别为 13/14、14/14、14/14，三轮重复失败为空，原 `attachment_contact_request_001` 三轮均通过。第 1 轮 `configured_profile_fact_question_001` 单独未通过 rubric，但全部硬断言通过；该轮候选 JSON 引用了配置中的 `skill_area`，评分理由仍质疑该事实有无引用，后两轮 rubric 通过。`LLM_GRADER_*` 未配置，评分回退到与业务相同的 `LLM_*` 模型，因此 rubric 属同模型自评，不能视为独立质量证明；摘要不记录密钥或模型输出，完整模型标识也未作为独立评估元数据留存。

合并主线 `2ab3be5` 后解决了 `workflows/AGENTS.md` 索引冲突，保留 HR 语义合同说明并纳入 `boss/unread_messages.py` 索引。合并后主树临时合成 CLI 回归 9 个测试方法通过；全量 `python -m unittest discover -s tests -v` 196 项通过，`python evals/promptfoo/validate_offline.py` 通过。未再次调用模型，未读取真实画像或业务数据库，未操作手机或发送消息。以上只证明本轮代码与合成评估结果，不代表未读工作流实机验收通过；未读多会话真实设备测试和业务库核对仍未完成。

## 十九、未读工作流运行期诊断与有限恢复（2026-12-06）

### 现状与缺口

当前 CLI 顺序为参数校验、`llm.preflight.check_llm_preflight()` 与画像合同校验、既有 SQLite 打开及完整性/九表检查、设备与 `BossActions` 装配，最后进入 `run_unread_message_batch()`。preflight 是工作流启动前共享的只读配置/提示词/画像/依赖检查；`doctor check` 独立展示该结果，`doctor fix` 是显式 CLI 初始化命令。现有 `doctor/fixer.py` 的常规修复覆盖本机配置/目录、可选数据库初始化和 ADB server 启动，未读工作流分支只初始化缺失模板/目录。它们没有在工作流错误边界中运行，也不适合对运行期故障一概调用。

工作流已有结构化 `BossActionError`（稳定原因、最近页面和副作用可能性）、unknown/inflight 停止合同以及退出时一次筛选状态恢复尝试；但 `BossActionError` 当前统一暂停，没有限次的页面只读重采与恢复审计。该缺口不要求重写 preflight 或既有 fixer。

### 职责与状态机

- CLI 保持既有预检、`--db`、数据库及设备装配合同；不触发 onboarding、通用 `doctor fix` 或 ADB 启动。
- `doctor/runtime.py` 提供纯只读的结构化故障分类，输入是已知动作阶段、稳定错误码、副作用标记和本轮恢复次数；它不读取 `.env`、画像、消息正文，不直接派发设备命令。
- 未读工作流仅在 `read_conversation_list` 这一已知只读阶段处理 `timeout` 或 `invalid_page` 且副作用标记明确为 false 的错误。恢复动作依次只读调用 `inspect_page()` 和一次 `read_conversation_list()`，不重放失败的导航、滚动、筛选、会话打开或聊天采集操作；两次检查都必须证实当前为消息页。
- 只有一次重采明确得到 `PageKind.MESSAGES` 的配对列表页，工作流才从这份新鲜列表状态继续；筛选状态仍按原合同重新核验。恢复失败、页面未知或状态不符均暂停。
- 本轮恢复次数上限为一次。后续故障直接暂停；错误可能已有副作用时不继续扫描，不重放沟通、输入或发送。

```mermaid
stateDiagram-v2
    [*] --> Running
    Running --> Diagnose: 已知只读列表读取抛结构化错误
    Diagnose --> Recheck: 阶段/错误在白名单且无副作用、预算可用、恢复数为0
    Diagnose --> Paused: 其他错误、可能副作用或恢复数已用
    Recheck --> Running: 单次重采证实消息列表页，筛选前置条件重新核验
    Recheck --> Paused: 重采失败、页面/筛选状态不符
    Running --> RestoreFilter: 扫描退出且本轮改过筛选
    RestoreFilter --> Completed: 原筛选状态核验恢复
    RestoreFilter --> Paused: 恢复失败并记录
    Running --> Paused: 输入/发送结果未知或身份/新鲜度未知
    Paused --> [*]
    Completed --> [*]
```

### 故障分类与允许动作

| 阶段/结果 | doctor 分类 | 自动动作 | 后续边界 |
|---|---|---|---|
| `read_conversation_list` 的 `timeout` 或 `invalid_page`，且 `effect_may_have_occurred=False` | 可尝试 `reread_messages_state` | `inspect_page()` 后只重采列表一次 | 两次检查都必须确认消息页；否则暂停 |
| 同一列表读取阶段但副作用标记为真，或恢复已用 | 不可自动恢复 | 无 | 保留现场并报告稳定错误码 |
| 设备离线/未授权、ADB/IME/app 缺失、配置/画像/依赖阻断 | 人工环境处理 | 不启动 server、不安装、不授权、不改配置 | 结构化报告给出具体检查项 |
| 身份歧义、新鲜度失败、数据库/schema 问题 | 不可自动修复 | 无 | 不降级身份/新鲜度合同，不改库 |
| 输入或发送 `unknown`、沟通可能已发生 | 不可重放 | 无输入/发送/网络重试 | 保留审计与当前页面，进入人工 reconciliation |
| 原筛选状态恢复 | 仅执行既有一次恢复合同 | 已有恢复函数尝试并核验，不对未知状态重复点击 | 成功/失败写入脱敏审计；失败暂停 |

通用 `doctor fix` 的初始化文件、目录、数据库和 ADB server 操作不在运行期恢复白名单。当前工作流失败时，不以第二次 ADB/UI 状态变化动作试错。

### 审计与验收矩阵

每次运行的结构化 `runtime_recovery` 摘要包括 `attempts`、`events`（阶段、稳定原因码、分类、允许动作、尝试次数、重检页面类型与终态）、`filter_restore` 及最终状态。摘要只写入现有 `operation_records.error_detail` 和单行 CLI JSON，不包含联系人、消息、模型原文、画像事实、ADB 输出或凭据。无恢复时 attempts 为零；筛选未修改时明确记为 `not_required`。

| 合成场景 | 必须观察到的结果 |
|---|---|
| 列表只读读取首次确定性 timeout，重采得到消息页 | 恢复一次，使用重采列表继续扫描 |
| 列表读取恢复失败或状态无法证明 | 结构化暂停，无重复导航/滚动/沟通/发送 |
| 输入/发送结果 unknown | 恢复次数为零，无输入/发送重放 |
| 运行期允许恢复故障再次出现 | 恢复总次数不超过一次并暂停 |
| 任意筛选退出路径 | 原筛选已核验恢复，或明确记录失败及原因 |
| 所有恢复与暂停路径 | CLI/数据库审计无合成消息正文 |

### 实施与离线验证

按上述合同新增 `doctor.runtime.diagnose_runtime_fault()`，并在未读工作流的消息列表只读读取边界调用。唯一可恢复故障为无副作用 `timeout`/`invalid_page`，运行内合计最多一次：重采当前前台页，再重读列表并再次证明消息页。工作流使用重读得到的当前列表状态继续既有筛选核验/扫描；恢复失败以 `runtime_recovery_failed` 暂停。发送 unknown、任何有副作用可能的动作和其他结构化错误不进入该分支。运行结果与 `operation_records.error_detail` 加入不含业务正文的 `runtime_recovery`，记录原因、动作建议、次数、重检页型、终态及筛选恢复/保留失败状态。

现有 `doctor check`、`doctor fix`、`llm.preflight.check_llm_preflight()` 合同未改；运行期分类器不调用 fixer。既有 fixer 的 ADB server 启动、缺失配置/目录、显式数据库初始化和 onboarding 模板修复继续只属于显式 doctor 命令。

临时合成回归 `python -m unittest data.tmp_checks.test_unread_runtime_recovery -v` 覆盖 8 个测试方法：运行期白名单分类及一次上限、正式 CLI parser/handler 到工作流路径的可修复读取后继续、重检失败暂停、副作用不确定不重采、当前发送 unknown 不触发恢复或第二次发送、历史 unknown pending 不触发设备动作、筛选恢复及恢复失败审计、审计不含合成聊天正文。该脚本位于忽略的 `data/tmp_checks/`，只使用 FakeActions、合成 Profile 与临时 SQLite；未读取 `.env`、画像、正式业务库、真实消息或网络，也未连接设备。

本轮 `python -m unittest discover -s tests -v` 为 209 项通过，`python evals/promptfoo/validate_offline.py` 通过，`git diff --check` 通过。历史临时闭环脚本 `data/tmp_checks/test_unread_cli_workflow.py` 在本工作树不存在；重跑其指定 unittest 命令得到 `ModuleNotFoundError`，且工作区搜索没有同名副本。因此不声称该历史 9 方法脚本已复跑；上述新增临时集验证本次运行期恢复合同。只完成离线机制验证，不代表未读工作流实机验收。

## 二十、正式未读 CLI 单会话无模型采集模式（2026-12-06）

新增 `--max-conversations N` 和 `--capture-only`，只由正式 `workflow unread-messages` argparse 路由接受。N 必须是正整数，在加载配置、打开业务库及构造设备前校验；缺省维持原先不限制行为。结果仅在启用新参数时添加 `execution_mode`、`conversation_limit` 与 `capture_count`，capture-only 另明确 `intent_judgment=not_performed`。参数不可用于 `new-jobs`，已有 `--db PATH` 的库路径覆盖、存在性/schema 检查不变。

capture-only 由正常业务路径显式跳过共享模型预检和画像加载；工作流也不导入或调用语义决策、事实草稿、等待话术适配器或 B2 发送器。流程仍验证消息列表和原筛选状态，只从明确 unread=true、分类为 HR、身份唯一的列表行选择候选；新发现先保存 pending 身份/行证据再打开，已有 pending 只有在列表中通过同一稳定身份唯一匹配后才恢复采集。聊天证据按原采集合同落入既有九表，完成后返回列表。N 达到后不再读取下个候选，立即进入筛选恢复收尾；unknown 导航/未读/身份/采集结果均暂停或跳过，不扩大候选范围。该模式即使同时给出 `--authorize-replies` 也不生成决定或发送。

本次可执行闭环检查保存在忽略的 `data/tmp_checks/test_unread_capture_only.py`，共 6 个临时方法：正式 CLI→workflow capture-only 上限 1 且第二未读会话未打开、决策/等待适配器及 `send_text` 零调用并绕过模型预检、列表筛选恢复、默认模式仍对两会话调用旧语义适配路径、pending 唯一匹配恢复不重复发现、unknown 导航/未读状态不扩展范围、缺失库不创建和无效预算启动前拒绝。该检查只使用 FakeActions、合成消息与独立临时 SQLite，不读取 `.env`、真实画像、真实聊天或正式业务库，不调用真实模型/网络/ADB，不操作手机或发送消息。

验证结果：`python -m unittest data.tmp_checks.test_unread_capture_only tests.test_cli.test_main tests.test_cli.test_workflow -v` 共 46 个测试方法通过（其中 capture-only 临时检查 6 个方法）；`python -m unittest discover -s tests -v` 共 204 项通过；`python -m compileall -q cli workflows/boss/unread_messages.py tests/test_cli/test_main.py` 与 `git diff --check` 通过。`git check-ignore -v data/tmp_checks/test_unread_capture_only.py` 确认临时工作流检查由 `data/` 忽略规则排除。所有工作流检查仅使用 FakeActions、合成消息与临时 SQLite；未读取 `.env`、真实画像、真实聊天、正式业务库或真实模型，未连接 ADB/设备、未发送消息。本轮只证明离线实现合同，未完成实机验收。
