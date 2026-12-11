# BOSS 未读 HR 单会话性能并行优化实施方案

> 状态：设计已确认；阶段 A（只读审核/决定与串行持久化拆分）、阶段 B（两分支同一 superstep 并行、汇合后串行持久化）、阶段 C（顶部三入口联合审核）与阶段 D（同帧证据复用与脱敏阶段计时）已离线实施并接线，阶段 E 完整实机验收未执行；阶段 E 前置实机观察见第二十三节（2026-12-09）；整体未实机验收。
> 确认日期：2026-12-07。阶段 A 实施日期：2026-12-08。阶段 C/D 实施日期：2026-12-08。
> 适用范围：`python -m cli workflow unread-messages` 的单手机、单会话主路径。
> 前置文档：[两个工作流的 LangGraph 引入实施方案](BOSS直聘_两个工作流的LLM截图审核点.md)。
> 本文只记录经用户同意的性能优化设计和实施顺序，不表示运行代码已修改，也不表示工作流已通过实机验收。

## 一、目标与边界

本轮优化解决未读 HR 工作流在完整单会话路径上耗时过长的问题。实测基线总耗时为 `175.2` 秒。主要等待来自多个串行的视觉模型审核和 HR 意图模型推理，设备操作与模型调用之间还存在空档。

设计目标如下。

1. 同一台手机继续只执行一个设备动作。页面采集、点击、输入、返回和截图严格串行。
2. 设备读取完成后，可以并行执行没有业务副作用的模型判断。
3. 一次页面状态的截图和 XML 在同一采集点保存，后续审核复用同一证据引用。
4. SQLite 写入、LangGraph 状态更新、运行计数、动作预留和证据序号只在汇合节点串行执行。
5. 顶部“发简历、换微信、换电话”改为同一次联合视觉审核，三个设备动作仍按业务顺序执行。
6. 保留现有 `unknown` 不重放、动作预留、幂等、检查点续跑和授权合同。

本轮不修改新职位批次工作流。新职位批次继续沿用其既有串行路径，待未读 HR 优化通过实机验收后再单独评估。

## 二、实测基线

最近一次完整单会话路径的验收目录为：

- `data/acceptance/one-unread-20261207-222555/live.json`
- `data/logs/device-343e0cbcf11b461ab794ef4b65aa1d98.jsonl`

计时起点为 `2026-12-07 22:25:56.656`，终点为 `2026-12-07 22:28:51.859`，总耗时 `175.2` 秒。设备 trace 共记录 20 个顶层操作，包含 `boss.inspect_page`、`boss.open_messages`、`boss.read_conversation_list`、`boss.open_conversation`、`boss.read_conversation`、多次 `boss.capture_recovery_evidence` 和三次 `boss.tap_chat_shortcut`。

按关键审核区间归集的大致耗时为：

| 区间 | 实测耗时 |
|---|---:|
| 未读筛选视觉审核 | 12.8 秒 |
| 聊天打开视觉审核 | 22.2 秒 |
| 上下文采集视觉审核 | 8.0 秒 |
| HR 意图判断 | 10.1 秒 |
| 简历入口视觉审核 | 6.4 秒 |
| 微信入口视觉审核 | 9.9 秒 |
| 电话入口视觉审核 | 29.3 秒 |
| 模型相关等待合计 | 约 98.8 秒 |
| 设备操作与模型等待间空档 | 约 76.2 秒 |

这些区间用于定位等待来源，部分区间包含少量设备读取，细分项存在四舍五入，不能当作互不重叠的精确账单。

### 基线的业务结果

`live.json` 的 `action_counts` 为 `total=3`、`pending=0`、`performed=0`、`unknown=0`、`not_performed=3`。本次路径审核并尝试了三个顶部入口，设备点击动作均未成功完成。

因此基线只能称为“完整单会话路径及三动作尝试”。不得写成“三动作验收成功”，也不得据此判断顶部动作业务通过。

后续补点简历的 `resume-after-preview.png`、`final.png`、`final.xml` 和 `supplement-resume.json` 属于同一验收目录中的独立补验运行，时间在 `22:31` 至 `22:35`。它们不并入上面的 `175.2` 秒基线，也不改变三动作计数。

## 三、当前代码事实

### 3.1 图结构

`workflows/boss/unread_graph.py` 当前由 `build_unread_graph()` 编译正式图。所有节点通过普通边和条件边串联，`build_unread_graph` 的说明也明确当前节点串行。

`UnreadGraphState` 使用 `TypedDict`。图状态没有并发 reducer，两个分支同时返回同一字段会产生覆盖风险。

`_UnreadRuntime` 保存 `RunContext`、`BossActions`、配置、数据库连接、计数和证据存储等共享依赖。并行节点可以读取该运行时对象，写入必须集中到汇合节点。

### 3.2 审核与持久化耦合

`_review()` 当前同时执行视觉模型审核和证据写入。并行前必须将它拆成纯审核结果和串行证据保存两个职责。

`decide()` 当前同时完成采集快照加载、HR 意图模型推理、回复话术生成、决定持久化和状态结果组装。并行前必须拆分模型结果与 SQLite 持久化。

`VisualEvidenceStore` 使用递增序号保存证据，不能让两个并行分支同时分配序号。

`actions/boss/recovery.py` 的 `capture_evidence()` 先读取页面和 XML，再串行截图。该顺序必须保持。

`llm/client.py` 使用阻塞式 `urllib.request` 发起模型请求。每次请求没有共享 HTTP 全局状态，可以在各自工作线程中运行。模型供应商的实际并发限额仍需在实施阶段实测。

### 3.3 顶部入口审核

`llm/visual_review.py` 当前为简历、微信和电话分别定义审核点和控件状态。电话入口的提示与状态判断已经读取三者，因此将顶部入口合并为一次联合审核符合现有视觉合同。

三个入口的点击和确认仍由工作流串行执行。联合审核只减少截图和模型请求，不并行点击设备。

## 四、设计原则

### 4.1 设备严格串行

以下操作不得同时发生：

- `dump_ui`、页面识别、前台应用读取和截图。
- 点击、输入、发送、返回、滚动和切换应用。
- 恢复弹窗、确认交换入口和点击顶部三个入口。
- 同一手机上的不同 HR 会话。

单个采集节点可以完成多次只读设备调用，但这些调用自身仍按设备接口顺序执行。

### 4.2 模型并行仅限只读判断

可以并行执行的节点必须满足：

- 不调用设备。
- 不写 SQLite。
- 不写证据目录。
- 不更新运行计数。
- 不占用动作预留。
- 不改变聊天正文或发送状态。
- 只返回本分支私有结果键。

上下文视觉审核和 HR 意图判断可以在同一张已保存的聊天证据上并行。顶部联合审核在证据来源稳定后可以使用同一帧。

### 4.3 汇合后统一写业务事实

汇合节点负责以下串行操作：

- 校验两个分支的结果是否完整。
- 将回复草稿或决定写入 `workflow_decisions`。
- 设置 `pending_decision_id`、`response_mode` 和 `intent`。
- 更新 `runtime.counts` 和已处理集合。
- 更新 LangGraph 检查点阶段。
- 决定进入拒绝收尾、顶部动作、回复或暂停。

### 4.4 页面证据同源

上下文审核和顶部入口审核必须引用同一次聊天打开后的 `capture_key` 和证据帧。复用条件为：

- 前台包仍为 BOSS。
- Activity 仍为当前聊天页。
- XML 中的目标会话身份仍一致。
- 截图与本轮采集属于同一 `capture_key`。
- 页面尺寸、方向、过滤状态和聊天打开状态没有变化。

任一条件不成立时，放弃复用并在设备串行节点内重新采集。

## 五、依赖矩阵

| 工作项 | 依赖 | 可并行 | 约束 |
|---|---|---|---|
| 未读筛选视觉审核 | 消息列表已读取 | 否 | 审核完成后才能应用筛选或扫描列表 |
| 打开会话与身份确认 | 已选中未读 HR | 否 | 身份不明时停止，不采集上下文 |
| 聊天上下文采集 | 会话身份已确认 | 否 | XML、截图和数据库采集快照必须在同一节点完成 |
| 上下文视觉审核 | 上下文采集快照可用 | 是 | 只读模型，不保存新证据 |
| HR 意图判断 | 上下文采集快照可用 | 是 | 只读模型，不写决定，不生成动作预留 |
| 决定与回复持久化 | 两个并行结果已汇合 | 否 | 串行写 SQLite，设置 `pending_decision_id` |
| 顶部三入口联合审核 | 决定为非拒绝，聊天证据仍有效 | 条件成立 | 一次模型返回三个控件状态，不点击 |
| 发简历入口动作 | 简历入口可操作 | 否 | 点击、确认弹窗和结果核对按现有合同 |
| 换微信入口动作 | 简历动作已收尾且微信入口可操作 | 否 | 设备动作串行 |
| 换电话入口动作 | 微信动作已收尾且电话入口可操作 | 否 | 设备动作串行 |
| 文本回复 | 顶部动作已收尾且存在已授权回复 | 否 | 输入、发送和新增出站核对串行 |
| 返回列表与筛选恢复 | 会话收尾完成 | 否 | 重新读取列表，不复用旧行坐标 |

## 六、目标 LangGraph

~~~mermaid
flowchart TD
    START([START]) --> C[打开会话并完成身份确认]
    C --> CAP[采集一次上下文、XML、截图与入库快照]
    CAP --> RV[分支 A 上下文视觉审核]
    CAP --> RD[分支 B HR 意图推理]
    RV --> J[汇合校验两个只读结果]
    RD --> J
    J --> P[串行持久化决定与回复]
    P --> REJ{明确拒绝}
    REJ -->|是| FIN[拒绝收尾]
    REJ -->|否| TOP[一次联合审核三个顶部入口]
    TOP --> RES[预留并执行发简历]
    RES --> WEC[预留并执行换微信]
    WEC --> PHO[预留并执行换电话]
    PHO --> REP[按需执行文本回复]
    REP --> ENDC[复读尾部与收尾]
    FIN --> ENDC
    ENDC --> END([END])
~~~

这张图保留设备动作的业务顺序。并行只出现在 `RV` 和 `RD` 两个只读分支。

### 6.1 第一版不并行的后续项

顶部联合审核放在 `P` 之后，便于把决定路由和动作授权保持在现有业务顺序内。第一版验收通过后，再评估让 `TOP` 与 `RD` 并行。该后续优化需要证明联合审核不依赖 HR 意图结果，并且仍使用同一页面帧。

## 七、图状态合同

并行分支必须返回不同字段。建议新增字段如下。

| 字段 | 内容 | 写入者 |
|---|---|---|
| `capture_review_result` | 审核状态、路由、原因码和安全证据引用 | 分支 A |
| `hr_decision_result` | 决定状态、路由、回复模式和安全结果句柄 | 分支 B |
| `top_entry_result` | 简历、微信、电话三个状态 | 顶部联合审核节点 |

每个并行节点只返回本分支字段，并附带本分支的 `stage` 作为局部追踪信息时，必须在汇合节点统一覆盖。不得让两个分支同时写顶层 `stage`、`status`、`pause_reason`、`counts` 或 `target_message_key`。

新增字段使用 `UnreadGraphState` 中可选字段，保持旧检查点可读取。图状态只保存枚举、原因码、相对证据引用和短哈希。聊天正文、回复草稿、PNG 字节和完整证据路径继续留在其现有受保护位置。

### 7.1 分支结果与敏感草稿

HR 意图分析会生成回复草稿。该草稿不直接放入 LangGraph 检查点。设计使用 `_UnreadRuntime` 内的本次运行结果存储保存：

- `result_handle`，为不可逆随机键。
- `decision_parameters`，包括回复模式、意图和原因码。
- `decision_text`，仅在本进程内存中保存到汇合持久化完成。

分支只把 `result_handle`、`status`、`route` 和安全的 `response_mode` 返回给图状态。汇合节点依据句柄读取本次进程内的草稿并写入现有业务记录。

进程在分支完成、汇合持久化前退出时，本次运行句柄会消失。续跑先检查句柄。句柄缺失时重新执行只读 HR 意图判断，不重放已经发生的设备点击。任何已经进入 `reserved`、`inflight` 或 `unknown` 的动作仍按现有恢复规则处理。

### 7.2 节点名与状态键

LangGraph 不允许节点名与同名字段冲突。建议使用以下名称：

| 用途 | 建议节点名 | 对应状态键 |
|---|---|---|
| 上下文视觉审核 | `review_context_frame` | `capture_review_result` |
| HR 意图推理 | `infer_hr_intent` | `hr_decision_result` |
| 汇合 | `merge_conversation_results` | 无 |
| 持久化 | `persist_conversation_results` | 无 |
| 顶部入口联合审核 | `review_top_entries` | `top_entry_result` |

不要使用 `capture_review_result` 或 `hr_decision_result` 作为节点名。

## 八、并行 fan-out 与 join

实施时使用当前 `langgraph 0.2.76` 已验证支持的列表汇合边。结构如下。

~~~python
builder.add_node("review_context_frame", nodes.review_context_frame)
builder.add_node("infer_hr_intent", nodes.infer_hr_intent)
builder.add_node("merge_conversation_results", nodes.merge_conversation_results)

builder.add_edge("open_capture", "review_context_frame")
builder.add_edge("open_capture", "infer_hr_intent")
builder.add_edge(
    ["review_context_frame", "infer_hr_intent"],
    "merge_conversation_results",
)
~~~

实际实施可在 `open_capture` 与两个分支之间增加普通节点，但两个分支必须在同一 superstep 启动。汇合边等待两个分支完成后才进入下一节点。

`merge_conversation_results` 只检查结果并决定下一节点。真正的 SQLite 写入放在 `persist_conversation_results`，确保两个模型分支都已结束。

### 8.1 分支结果形态

每个分支都必须把异常转换为私有结果，不把普通异常抛到图外。建议结果至少包含：

- `status`，取值为 `ok`、`pause`、`model_error` 或 `invalid`.
- `route`，取值为 `proceed`、`pause` 或 `none`.
- `reason`，使用现有原因码词表中的稳定字符串。
- `evidence_ref`，使用相对引用。
- `result_handle`，仅 HR 分支使用。

分支返回后，汇合节点统一转换 `pause_reason`，并调用现有 `_pause()` 语义。不得在两个分支中各自设置暂停字段。

## 九、纯审核与持久化拆分

### 9.1 上下文视觉审核

第一阶段修改 `workflows/boss/unread_graph.py` 的 `_review()`：

1. 增加只读模型审核辅助函数，只加载已保存的帧并返回视觉结果。
2. 由 `review_context_frame` 调用只读辅助函数。
3. 保存视觉结论和证据引用到分支私有结果。
4. 在汇合节点按现有方式保存审核记录。
5. 证据序号和模型证据元数据仍由串行代码递增。

不得让两个分支同时调用 `VisualEvidenceStore` 的写入方法。

### 9.2 HR 意图判断

第一阶段修改 `decide()`：

1. 增加只读决策辅助函数，加载 `capture_key` 对应快照并调用 HR 模型。
2. 将模型参数、回复模式和草稿写入本次运行结果存储。
3. 把安全字段返回为 `hr_decision_result`。
4. 在 `persist_conversation_results` 中调用现有决定持久化接口。
5. 持久化成功后再设置 `pending_decision_id`、`intent` 和 `response_mode`。

`records.hr_reply_state()` 的已完成检查必须在分支开始前完成。已有 `performed` 消息直接进入收尾路由，不启动多余模型调用。

## 十、顶部三入口联合审核

### 10.1 审核输入

联合审核使用聊天打开后保存的同一帧，以及对应 XML。输入应包含：

- 当前聊天页截图。
- 当前页面类型和目标会话引用。
- 三个入口的控件候选、文字、点击区域和可点击状态。
- 当前已存在的请求中、已完成或未知角标状态。
- 目标 HR 身份核验结果。

身份核验仍使用现有 `identity_required` 合同。联合审核不能绕过聊天目标身份核对。

### 10.2 审核输出

一次审核返回三个独立状态：

| 入口 | 可接受状态示例 | 后续动作 |
|---|---|---|
| 简历 | `actionable`、`already_requesting`、`missing`、`unknown_badge` | 按现有顶部入口合同预留或跳过 |
| 微信 | `actionable`、`already_requesting`、`missing`、`unknown_badge` | 按现有合同预留或跳过 |
| 电话 | `actionable`、`already_requesting`、`missing`、`unknown_badge` | 按现有合同预留或跳过 |

任一入口返回未知或模型结果不符合 schema 时，只暂停该入口后续动作，保留已确认事实。不得因为一个入口未知而伪造其它入口状态。

模型输出必须经过严格 schema 校验。状态与控件证据不一致、存在歧义或截图不清时，结果为 `pause` 或 `unknown`，不能直接执行。

### 10.3 三个动作仍串行

联合审核完成后仍执行：

1. 简历入口预留、点击、弹窗确认和结果观察。
2. 微信入口预留、点击、弹窗确认和结果观察。
3. 电话入口预留、点击、弹窗确认和结果观察。

每一步继续检查前置状态。简历动作失败或结果 unknown 时，是否继续由现有合同和聊天状态决定。不得在联合审核后并发点击三个入口。

### 10.4 无联合 schema 时的回退

如果联合 schema 或提示词不能稳定区分三个入口，回退为现有三次审核。该回退仍可保留上下文与 HR 意图并行，不阻止第一阶段交付。

## 十一、设备采集与证据复用

### 11.1 单次采集

`open_capture` 完成身份确认后，一次读取：

1. 当前聊天页 XML。
2. 目标会话和联系人身份。
3. 当前页面截图。
4. 可见消息、滚动位置和尾部状态。
5. 采集快照入库。

调用顺序保持现有 `capture_evidence()` 的串行模型。截图必须与 XML 属于同一次页面读取。

### 11.2 复用范围

以下审核优先复用同一帧和 XML：

- 上下文视觉审核。
- HR 意图判断。
- 顶部三入口联合审核。

顶部入口状态来自刚采集的同一聊天帧时，不再单独读取 XML 和截图。若页面在 HR 意图判断期间发生变化，顶部审核先做页面和身份复核，再决定是否重新采集。

### 11.3 一致性门槛

复用证据前核对：

- `capture_key` 未变化。
- 前台包和 Activity 仍为 BOSS 聊天页。
- 会话稳定身份仍匹配。
- 证据文件可读。
- 截图尺寸和方向未变化。
- XML 中目标消息和控件集合仍可用于本次审核。

页面前台、身份或尺寸不一致时，在设备串行节点重新采集。不得让视觉分支直接切换应用或滚动页面。

## 十二、失败与恢复

### 12.1 分支失败

分支只返回结果，不改变业务事实。汇合节点按以下顺序处理：

1. 上下文视觉审核失败时进入暂停，保存当前阶段和证据引用。
2. HR 意图模型失败时进入暂停，保留已保存采集快照，允许后续从只读模型重新开始。
3. 两个分支都成功但结果冲突时进入暂停，不执行顶部动作。
4. HR 明确拒绝且上下文审核成功时，可以进入拒绝收尾，不要求顶部联合审核。
5. 顶部联合审核失败时进入暂停，不点击任何入口。

### 12.2 检查点续跑

旧检查点中 `stage=workflow_paused` 的记录继续走现有恢复路由。新图不改变已有 `resumed_stage`、`pending_decision_id` 和动作预留的含义。

并行节点完成后，检查点可能已经记录分支完成。若进程重启后 `result_handle` 不存在，汇合节点把会话送回只读 HR 意图节点重新计算。该重算不包含设备动作，也不重放历史 `unknown`。

若分支期间已发生遗留 `unknown`，必须检查当前页面、动作记录和新增出站后再决定。不得因为并行优化而自动重试。

### 12.3 幂等要求

- 已有 `performed` 回复或顶部动作不重放。
- `reserved` 动作遵循现有抢占和恢复规则。
- `not_performed` 只在确认没有副作用后按现有业务决定是否继续。
- 新分支不得生成新的人工待办。
- 新分支不得更新证据序号。
- 汇合持久化失败时保留分支结果引用并暂停，不执行下一步设备动作。

## 十三、审计与计时

现有设备 trace 保留每次设备操作的 `duration_ms`。性能优化新增以下内部计时，不记录聊天正文、截图字节、凭据或完整本机证据路径。

| 字段 | 含义 |
|---|---|
| `phase` | `capture`、`context_review`、`hr_intent`、`merge`、`top_entries`、`resume`、`wechat`、`phone`、`reply` |
| `started_at` | 单调时钟起点 |
| `duration_ms` | 本阶段耗时 |
| `wait_ms` | 等待另一分支或设备的时间 |
| `status` | `ok`、`pause`、`error`、`unknown` 或 `not_performed` |
| `result_handle` | 本进程短随机键，不包含聊天内容 |

`live.json` 继续输出现有计数。可增加不含正文的 `phase_timings`，用于比较并行是否真实发生。只有两个模型分支的时间窗口发生重叠，才可报告并行节省。

验收报告至少列出：

- 总耗时。
- 两个并行分支的开始和结束时间。
- 汇合等待时间。
- 顶部联合审核耗时。
- 三个设备动作的实际计数。
- 是否存在 unknown 或未测分支。
- 与 `175.2` 秒基线的差值。

## 十四、兼容性

### 14.1 旧 SQLite 检查点

新增图状态字段全部可选。旧检查点没有这些字段时，条件路由继续依据 `stage`、`pending_decision_id`、`resume_state`、`wechat_state` 和 `phone_state`。

旧检查点已完成 `decide` 且已持久化决定时，不回落到新分支重新写决定。

### 14.2 旧数据库记录

新增字段只用于图内调度。现有九张业务表、动作预留和审计接口保持原义。若需要保存并行审核结果，复用现有决定和审核记录，不新增业务表。

### 14.3 CLI 与输出

CLI 命令、参数和单行 JSON 兼容性保持。`--authorize-replies`、`--authorize-resume`、`--authorize-wechat` 和 `--authorize-phone` 的授权范围不因并行改变。并行分支本身不获得任何发送或顶部动作授权。

### 14.4 新职位批次

`workflows/boss/new_jobs.py` 本轮不接入并行节点。只有未读 HR 新图通过实机和恢复验收后，才为新职位批次单独编写同等方案。

## 十五、分阶段实施

### 阶段 A，拆分只读审核与持久化

改动范围：

- `workflows/boss/unread_graph.py`
- `workflows/boss/hr_decision.py`
- `workflows/boss/unread_visual.py`
- `tests/test_workflows/test_workflows.py`

交付内容：

- 上下文视觉审核返回纯结果。
- HR 意图判断返回纯结果。
- 汇合后串行持久化。
- 图仍串行，行为与现有测试一致。

进入下一阶段的条件：

- 合成图测试证明两个只读结果节点可以被单独调用。
- 旧检查点恢复测试通过。
- 没有新增真实聊天正文进入图状态。
- 本轮不操作手机。

### 阶段 B，接入两分支并行

改动范围：

- `workflows/boss/unread_graph.py`
- 图状态合同及路由函数
- 图编排测试

交付内容：

- `review_context_frame` 与 `infer_hr_intent` 在同一 superstep 启动。
- `merge_conversation_results` 等待两个分支。
- SQLite、计数和证据写入只在汇合后发生。
- 分支异常转换为稳定暂停结果。

进入下一阶段的条件：

- 可运行检查证明两个分支实际重叠。
- 两个分支都只返回私有键。
- `unknown`、`not_performed` 和 `resumed` 分支保持现有合同。
- 全量标准库测试通过。

### 阶段 C，顶部入口联合审核

改动范围：

- `llm/visual_review.py`
- `llm/prompts/visual_review/system.md`
- `workflows/boss/unread_visual.py`
- `workflows/boss/unread_graph.py`
- 相关合成测试

交付内容：

- 一次审核返回三个入口状态。
- 三个设备动作仍串行。
- 审核失败、schema 不符和页面不一致进入暂停。
- 旧的单入口审核保留为回退路径。

进入下一阶段的条件：

- 合成图像证据可以区分三个入口。
- 非法响应不会放行动作。
- 已有请求中、缺失和未知角标都有明确路由。
- 工作树外合成验收通过。

### 阶段 D，证据复用和计时

改动范围：

- `actions/boss/recovery.py`
- `workflows/boss/unread_visual.py`
- `workflows/boss/unread_graph.py`
- `cli/commands/unread_messages.py`

交付内容：

- 上下文和顶部审核复用同一个聊天帧。
- 重新采集仅在页面或身份不一致时发生。
- 输出阶段计时，不记录敏感内容。

### 阶段 E，完整实机验收

改动范围：

- 仅限验收脚本和本机忽略目录。
- 运行代码不得借验收临时放宽授权、动作预留或 unknown 合同。

交付内容：

- 同等设备、同等模型配置和同等单会话路径上的完整计时。
- 新旧路径对照。
- 实际动作计数及未知结果。
- 恢复和重启证据。

## 十六、验收指标

### 16.1 性能目标

| 里程碑 | 目标 | 说明 |
|---|---:|---|
| 当前基线 | 175.2 秒 | 单会话完整路径及三动作尝试 |
| 阶段 B 保守目标 | 130 至 150 秒 | 上下文审核与 HR 意图并行，顶部联合审核生效 |
| 阶段 D 探索目标 | 90 至 125 秒 | 证据复用、确定性入口判断和联合审核稳定后达到 |
| 最低改进门槛 | 少于 160 秒 | 必须同设备、同模型、同页面条件 |

阶段 B 的保守目标优先。90 至 125 秒作为证据复用和顶部联合判断全部生效后的探索目标，不能在单个实验室样本上宣称稳定达到。

### 16.2 功能门槛

性能改进只有在以下条件同时满足时才算阶段通过：

- 会话身份和目标一致。
- HR 意图与离线/合成规则一致。
- 顶部三个入口状态无伪造。
- 三个设备动作按顺序执行，动作计数真实。
- 明确拒绝不执行非拒绝动作。
- 恢复后的阶段与检查点一致。
- `unknown` 不重放。
- 旧检查点可以续跑。
- 单行 JSON 输出可解析。

### 16.3 实测用例

1. 新未读 HR，HR 意图为非拒绝，三个顶部入口可操作，按授权和页面事实执行串行动作。
2. 已回应且无需再发，不重发简历。
3. 明确拒绝，不执行顶部动作。
4. 简历入口已有请求中，跳过简历并进入后续可操作入口。
5. 微信或电话入口弹窗，确认动作和页面结果核对串行。
6. 一个并行模型分支失败，工作流暂停，设备无下一步自动动作。
7. 分支完成后重启，检查点恢复，句柄缺失时只重算模型。
8. 页面在并行审核间发生变化，顶部审核重新采集或暂停。
9. 两个分支完成顺序不同，最终持久化结果一致。
10. 手机同时只有一次设备操作，trace 无重叠设备动作。

## 十七、风险与回退

### 17.1 模型并发限额

两个模型请求在同一窗口内发出，可能触发供应商速率限制。实施时记录两个请求的状态和错误码。若持续出现并发限流，阶段 B 回退为串行，阶段 C 仍可单独评估。

### 17.2 状态合并冲突

LangGraph 对同名状态键采用覆盖语义。所有并行分支必须返回不同键。发现同名写入时立即停止该变更，回到分支合同设计，不以扩大 reducer 范围掩盖冲突。

### 17.3 证据序号竞争

并行分支不得共享 `VisualEvidenceStore.sequence`。证据保存集中在汇合节点或采集节点。若出现序号竞争，保留已有证据并回退到串行审核。

### 17.4 顶部联合审核漏判

三入口联合模型可能把某一入口状态混淆。严格 schema 校验、控件候选和未知状态回退必须同时存在。若合成集不能稳定区分，回退三次审核。

### 17.5 检查点兼容

新增字段可能导致旧检查点恢复分支变化。阶段 A 和 B 各自完成旧检查点测试后再进入下一步。发现兼容问题先恢复旧路由，不清理验收数据库。

### 17.6 回退顺序

按阶段独立回退：

1. 关闭顶部联合审核，恢复三次独立审核。
2. 关闭两分支并行，恢复串行 `decide`。
3. 保留审核与持久化拆分时，行为仍与现有工作流一致。
4. 保留旧检查点、数据库和证据目录，不回滚或删除业务记录。

## 十八、实施文件清单

| 文件 | 预期改动 |
|---|---|
| `workflows/boss/unread_graph.py` | 拆分审核与决定节点、并行边、汇合节点、路由和状态键 |
| `workflows/boss/unread_visual.py` | 联合顶部审核、同帧复用、严格结果校验 |
| `workflows/boss/hr_decision.py` | 只读模型结果与决定持久化拆分 |
| `llm/visual_review.py` | 顶部三入口联合审核点和输出合同 |
| `llm/prompts/visual_review/system.md` | 联合审核提示词和未知状态规则 |
| `cli/commands/unread_messages.py` | 输出阶段计时，保持单行 JSON 和授权参数兼容 |
| `tests/test_workflows/test_workflows.py` | 图并行、汇合、旧检查点和失败路由测试 |
| `tests/test_boss_messages.py` | 顶部联合审核、证据复用和断开边界测试 |
| `docs/AGENTS.md` | 新增本文索引 |
| `AGENTS.md` | 更新根目录文档索引 |

`llm/client.py` 预期无需改变。如果实施发现并发传输需要共享状态，应先说明原因再改。

## 十九、待实机验证项

本文设计尚未完成以下实际验证：

- 两个模型分支在真实环境中确实重叠。
- 真实模型供应商允许两个请求并发。
- 顶部联合审核在三种入口状态下能够稳定返回。
- 同帧复用不会遗漏页面变化。
- 三个顶部动作仍然按顺序完成。
- 分支失败后可以从检查点继续。
- 重启后缺失结果句柄只重算模型，不重放设备动作。
- 优化后的总耗时达到阶段目标。
- 旧验收数据库可以读取新图检查点。
- 单行 JSON、授权参数和 evidence 目录保持兼容。

上述项目完成前，本文状态保持“阶段 A–D 已离线实施，阶段 E 未实施，整体未实机验收”。阶段 C/D 已把顶部三入口联合审核接入正式图，并让联合审核只绑定其实际使用的那一帧：缓存记录本次 `capture_key` 与 `evidence_ref`，串行点击前重新核验当前 BOSS chat、目标身份与屏幕尺寸，任一不符即回退重采而不用旧帧放行；采集审核失败也在串行节点留下脱敏审计。以上均为离线与合成验证，不代表实机通过。

## 二十、阶段 A 实施记录（2026-12-08）

本轮只实施第十五节阶段 A：把上下文视觉审核与 HR 意图推理改成只读计算，把 SQLite、证据、计数与 checkpoint 写入集中到其后的串行节点；图仍按普通边串行，行为与阶段 A 前等价，为阶段 B 的并行边做准备。未操作真实手机、真实模型、正式业务库、画像或 `.env`。

改动文件：

- `workflows/boss/unread_capture.py`：新增 `prepare_capture(opened)` 构造含聊天正文的 `capture`/`entries` 并先落部分快照，`commit_capture(...)` 提交正式消息与完整快照；`_collect(..., commit=False)` 复用同一构造且不提交。
- `workflows/boss/unread_graph.py`：
  - `UnreadGraphState` 新增可选字段 `capture_frame_ref`、`capture_handle`、`capture_review_result`、`hr_decision_result`。
  - `_UnreadRuntime` 新增本进程 `scratch`（`secrets.token_hex` 不可逆句柄）、`reviews`（只读审核结果按证据引用暂存，脱敏）。
  - `open_capture` 只做设备动作、`_review_open`、采集上下文帧、`prepare_capture`、保存本进程句柄，不提交正式写入。
  - 新增 `review_context_frame`（回读已保存帧，调 `review_stage` 得 `capture_review_result`，不写 `save_visual_review`）、`infer_hr_intent`（内存 capture 或已存快照做 HR 判断，得 `hr_decision_result`，不写库、不更新计数）、`merge_conversation_results`（校验两结果，任一失败只暂停）、`persist_conversation_results`（依次 `save_visual_review`→`commit_hr_capture`→`save_hr_decision`/`save_hr_followup`→计数→`_update_checkpoint`）。
  - `_review` 拆分为只读 `_review_readonly` 与写库 `_save_review`；`decide` 拆分为只读 `_decision_result` 与写库 `_persist_decision`，旧 `decide` 路径保留用于 pending 续接与回复重采集后的续判。
  - 边：`open_capture -> review_context_frame -> infer_hr_intent -> merge_conversation_results -> persist_conversation_results`；`resume_pending` 仍走旧 `decide` 节点。
  - `VisualEvidenceStore` 序号只在串行节点（`open_capture` 采集、`persist_conversation_results` 写审核记录）分配。
- `workflows/boss/AGENTS.md`、`workflows/AGENTS.md`：同步节点、接口与阶段 A 状态。
- 本文：状态与本节实施记录。

离线验证（`data/tmp_checks/verify_phase_a.py`，忽略目录，未提交）：假 actions/transport + 临时 SQLite，37 项检查全部通过，覆盖：

- `open_capture` 后仅有部分快照，`hr_decision` 与 `hr_messages` 为 0；
- `review_context_frame`、`infer_hr_intent` 独立调用且不写库、不增计数；
- 汇合后 `persist_conversation_results` 才写正式消息、complete 快照、决定与审核记录；
- 图 `values()`、持久化返回与断点摘要均不含聊天正文、回复草稿或 PNG 字节；
- 旧检查点按 `stage`/`pending_decision_id` 路由、缺新字段时只读节点保守暂停、新节点注册与串行边成立；
- `python -m unittest discover -s tests -v` 260 项通过；`git diff --check` 无错误。

未测项：真实模型并发、真实设备、真实证据复用与阶段 B–E。阶段 A 不产生并行收益，不宣称性能改善或实机通过。

## 二十一、阶段 B 实施记录（2026-12-08）

本轮只实施第十五节阶段 B：让 `review_context_frame` 与 `infer_hr_intent` 在同一 superstep 并行启动，`merge_conversation_results` 用列表汇合边等待两个只读分支后再统一串行持久化；设备动作、SQLite、证据序号、计数与动作预留仍保持单线程串行。未操作真实手机、真实模型、正式业务库、画像或 `.env`。

线程约束核对（先验证后实施）：`langgraph==0.2.76` 同步 runner 的 `tick` 在单任务且无超时/waiter 时走主线程，而多任务 superstep 走 `ThreadPoolExecutor`。用最小图实测：串行单节点 tid 为主线程；`open_capture` 扇出两分支的 tid 均为工作线程且时间窗口真实重叠；汇合节点回到主线程且晚于两分支结束。业务库连接由 `database/queries.py:open_db` 用默认 `check_same_thread=True` 创建，故两分支绝不可访问该连接。

改动文件：

- `workflows/boss/unread_graph.py`：
  - `_route_after_capture` 在 `capture_result ∈ {performed, needs_review}` 时返回 `["review_context_frame", "infer_hr_intent"]`，实现同一 superstep 扇出。
  - `build_unread_graph` 用 `add_edge(["review_context_frame", "infer_hr_intent"], "merge_conversation_results")` 列表汇合边取代旧的两条串行边；新增 `infer_hr_intent_serial` 节点与 `_route_after_serial_intent`。
  - 新增 `_decision_prefetch`：`open_capture` 串行读取 `records.hr_reply_state`/`records.previous_hr_decision`，连同 `capture` 存入 `prepared["decision_prefetch"]`；`_decision_result` 新增 `prefetch` 参数，传入时不访问业务库。
  - `infer_hr_intent` 改为只用本进程 `capture` 与预取事实计算；句柄缺失（进程重启/旧检查点）返回 `status=recompute`，不在工作线程回读数据库。
  - `merge_conversation_results` 见 `status=recompute` 返回 `stage=merge_recompute`；`_route_after_merge` 据此转 `infer_hr_intent_serial`，该节点在主线程按 `capture_key` 回读已存快照补算，再经 `_route_after_serial_intent` 回汇合复检，不重放任何设备动作。
  - `_UnreadRuntime` 新增 `threading.Lock` 的 `scratch_lock` 保护 `scratch`/`reviews`，新增 `put_review`/`pop_review`；`persist_conversation_results` 改用 `pop_review`。
  - `review_context_frame` 的追溯模型审核与 payload 构造异常均收敛为私有暂停结果，保证分支异常不抛到图外；两分支只返回 `capture_review_result`/`hr_decision_result` 私有键，不写顶层 `stage`/`status`/`pause_reason`/`counts`/`target_message_key`。
- `workflows/boss/AGENTS.md`、`workflows/AGENTS.md`：同步节点、接口、线程约束与阶段 B 状态。
- 本文：状态与本节实施记录。

离线验证（`data/tmp_checks/`，忽略目录，未提交）：

- `verify_phase_b.py`（假 actions/transport + 临时 SQLite + 正式 `build_unread_graph`）27 项：两分支真实时间重叠（合成延迟 0.3s，overlap≈0.31s）且均在非主线程；各只返回私有键；分支时间窗口内零 `save_visual_review`/`save_hr_decision`/`commit_hr_capture`、零设备动作；汇合后单次 `commit_hr_capture` 且晚于两分支结束；最终态不含聊天正文/草稿/PNG 基址；视觉分支读帧失败时整体暂停，零新增 `hr_decision`/`hr_messages`/写入/设备动作。
- `verify_phase_b_recovery.py` 18 项：句柄缺失→`recompute`→串行按 complete 快照补算 `ok`，零设备动作、零新增消息；`hr_reply_state=performed` 经串行预取短路为 `already_answered` 且零模型调用；旧检查点路由、`capture` 扇出与 `merge` 补算路由成立。
- `verify_phase_b_edges.py`：正式图具备扇出/汇合/补算边，且不再存在旧的两条串行边。
- `python -m unittest discover -s tests -v` 260 项通过；`git diff --check` 无错误。

未测项：真实模型并发限额、真实设备总时长、真实证据复用与阶段 C–E。阶段 B 只在合成延迟下证明两分支真实重叠与“汇合前零写入”；不宣称真实性能改善、真实模型并发或实机通过。

## 二十二、阶段 C/D 实施记录（2026-12-08）

本轮只实施第十五节阶段 C（顶部三入口联合审核）与阶段 D（同帧证据复用与脱敏阶段计时），按第十至十四节把二者在生产图中接线。设备动作仍严格串行；未操作真实手机、真实模型、正式业务库、画像或 `.env`；不宣称性能改善或实机通过。

改动文件：

- `workflows/boss/unread_visual.py`：新增 `TopEntryReview` 与 `review_top_entries(...)`。后者用同一 `CapturedFrame` 只构建并发出**一次** `unread_top_entries/entry_check` 视觉请求，经 `top_entry_states` 拆成简历/微信/电话三个 `TopEntryState`；审核失败、schema 不符或身份/前台不一致时 `entries` 为空，调用方据此把三入口全部视为未知，不放行任何点击。该函数只读模型，不点击、不写库、不分配证据序号。复用既有 v5 联合审核合同（af20b99），不新增合同。
- `workflows/boss/unread_graph.py`：
  - 新增节点 `review_top_entries`（`decide`/`persist` 之后、`resume_action` 之前）：仅当 `top_authorized`（任一顶部动作被授权）时执行；优先复用 `capture_frame_ref` 指向的同一聊天帧（`_reuse_or_capture_chat_frame` 仅当帧可读、前台包仍为 BOSS、页面仍为聊天页时复用，否则在串行节点重采一帧）；一次性审核后把三入口状态按会话存入 `_UnreadRuntime.top_entries`，并写 `top_entry_result` 脱敏摘要（证据引用、页面、三入口状态词，不含正文）。同一会话已审核过则不重复请求模型；审核失败/schema 不符暂停；`recover` 路由经新增 `review_top_entries`→`recover`→`review_top_entries` 边回到本节点。
  - `run_top_entry_review` 装饰 `@_timed("top_entries")`，其余受测节点用 `_timed` 记录 `capture`/`context_review`/`hr_intent`/`persist`/`resume`/`wechat`/`phone`/`reply`；`merge_conversation_results` 单独记录 `merge` 并计算真实汇合等待 `wait_ms`（本节点开始时刻减两分支最晚结束）。
  - 三个动作节点 `resume_action`/`wechat_action`/`phone_action` 在无既有动作预留、且缓存未被先前动作改变页面时，优先消费联合审核状态（`_fresh_joint_entry`/`_apply_joint_entry`）：可操作即用同一采集帧执行一次点击，并 `mark_top_touched` 使缓存失效，后续入口重新采集与审核，避免用陈旧授权；请求中/已完成按既有合同记录跳过；缺失或无法判读返回 `None` 回退到各入口单独重采审核。
  - `open_capture` 采集新会话时 `drop_top_entries` 释放上一会话缓存；`finish_conversation` 收尾时释放本会话缓存。`admission` 输出 `top_authorized`；`UnreadGraphState` 新增可选字段 `top_authorized`、`top_entry_result`，旧检查点不因缺字段改变路由。
  - `_UnreadRuntime` 新增 `phase_timings`/`top_entries`（均用 `scratch_lock` 保护）与 `record_phase`/`phase_timing_payload`/`latest_phase_end`/`put_top_entries`/`get_top_entries`/`mark_top_touched`/`drop_top_entries`；`_result_payload` 输出 `phase_timings`，只含阶段名、单调起止、耗时/等待毫秒与状态词，不含聊天正文、模型原文、截图字节或证据绝对路径。
- `workflows/boss/AGENTS.md`、`workflows/AGENTS.md`：同步节点、联合审核接口、计时与阶段 C/D 状态。
- 本文：状态与本节实施记录。

离线验证（工作树外 `D:/Temp/opencode/unread-d-verification/`，不提交）：

- `python D:/Temp/opencode/unread-d-verification/verify_phase_d.py --repo . --mode baseline --json-out ...`：21 项真实断言通过（基线语义、证据复用/失效/不可读/身份改动探针、设备串行、脱敏与单行 JSON 不变）。
- `python D:/Temp/opencode/unread-d-verification/verify_phase_d.py --repo . --mode final --json-out D:/Temp/opencode/unread-d-verification/cd-worker.json`：26 项全部通过，四道硬门槛成立——(1) `phase_timings` 存在且含 capture/context_review/hr_intent/merge/persist/top_entries/resume/wechat/phone/reply；(2) 上下文审核与 HR 意图两分支模型窗口真实重叠、屏障探针 confirmed 且 3/3 轮一致；(3) 每轮 `unread_top_entries/entry_check` 真实调用**恰一次**（`joint_calls=1`，非伪造计时键）；(4) 该联合请求帧 `source_ref` 等于上下文审核采集帧 `capture_frame_ref`（`same_frame=True`）。脚本的两组自证（伪造计时零调用、旧单入口同帧却联合异帧、重复联合三个反例 + 正确联合正例；v5 合同三项混合状态与非法状态拒绝）均通过。
- `python -m unittest discover -s tests -v`：271 项通过；`git diff --check` 无错误。

未测项：真实模型并发限额与顶层联合审核在三种入口状态下的真实稳定性、真实设备总时长、真实证据复用不漏页面变化、阶段 E 完整实机验收。本轮只在合成假设备/假 transport + 临时 SQLite 下证明接线与门槛成立，不宣称真实性能改善、真实模型行为或实机通过。

## 二十三、阶段 E 前置实机观察（2026-12-09 01:09–01:12）

本次真机运行时间晚于会话上限收尾修复提交 `c4be148`（2026-12-09 01:02），且收尾行为与该修复一致（在消息页恢复筛选）；`run.json` 不记录代码版本，代码版本按本机提交时间与运行目录时间推断。模式为真实模型 `decision`，命令限制 `--max-conversations 1`；回复、简历、微信、电话四个授权开关均未开启。验收库为忽略目录 `data/acceptance/live-20261209e/business.sqlite3`，不提交该库。

`live-20261209e/run.json` 的阶段计时如下：

| 阶段 | duration_ms | 单调时钟窗口（如有） |
|---|---:|---|
| capture | 33261.4 | — |
| context_review | 8014.0 | 108788.2460–108796.2598 |
| hr_intent | 20320.1 | 108788.2460–108808.5662 |
| merge | 0.037 | 等待 8.211ms |
| persist | 53.1 | — |
| top_entries | 0.005 | `top_authorized=false`，未执行联合审核 |
| resume | 0.017 | — |
| wechat | 0.029 | — |
| phone | 0.014 | — |
| reply | 3025.2 | — |

`context_review` 的完整窗口落在 `hr_intent` 窗口内，二者重叠约 8014ms，说明两分支在这次真机运行中真实重叠；汇合等待为 8.211ms。

运行计数：`discovered=1`、`opened=1`、`evidence_saved=1`、`decisions=1`、`no_reply=1`、`human_tasks_created=1`、`human_tasks_pending=1`、`system_skipped=1`、`filter_applied=1`、`filter_restored=1`、`resume_not_authorized=1`、`wechat_not_authorized=1`、`phone_not_authorized=1`；`action_counts.total=0`、`unresolved_pending=0`。运行以 `status=partial`、`reason=conversation_limit_reached`、`stage=finalized` 收尾，`final_page=messages`，`runtime_recovery.filter_restore.status=restored`。

结论与缺口：并行分支在真机上实际重叠；单会话上限收尾在消息页恢复了筛选。顶部三入口联合审核后的真实点击路径一次也未执行，因为三种动作均未授权。新旧路径对照、分支失败暂停、重启恢复和旧检查点兼容均未验证。2026-12-09 白天之后的 `c4ec463`（聊天页打开/采集/回复不再按列表身份拦截）以及 `04bec31`、`746b604`（回复前向上补读 JD 历史）不在本次凌晨证据覆盖范围。

以上为阶段 E 前置观察，阶段 E 完整验收仍未执行。
