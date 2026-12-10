# BOSS直聘_消息Inbox工作流_实施计划

> 更新于 2026-12-10。状态：T1–T7 离线已实施，未实机。已有本地查询/生命周期、verify/reply CLI、pending 清理保护、统一会话身份和同机设备锁；仅用独立合成 SQLite/假设备验证，未连接设备、正式业务库或真实模型。T8 实机验收与 T9 export/apply 未实施。

## 一、目标与范围

在现有未读 HR 采集和语义判断之上，提供一个本地 **inbox**：把所有已采集的未读会话整理成可审阅清单，把需要人工决定的待办挑出来，支持统一核对、回复和关闭。

首版范围：

- 只处理 BOSS，`platform='boss'`。
- `unread-messages` 仍是“把手机未读整理进库”的唯一同步入口；inbox 不自己扫未读、不替代未读工作流。
- `inbox list` / `inbox show` 只读数据库，不碰设备。
- `inbox verify` 回到手机逐条核对，只做定位、打开、读取，不发送。
- `inbox reply` 发送一条人工答复；`inbox dismiss` 关闭待办但不发送。
- 不新增业务表，不修改九表结构；待办状态落在 `workflow_decisions`。

不包含：

- 网页或图形界面。
- 人工答复自动回填画像事实（后续独立设计）。
- 一条待办多次人工消息，或附件、图片、语音回复。
- 已读会话的主动补采、跨设备、跨平台、定时同步。
- 自动修改手机上的会话或消息，除显式 `reply` 发送外。

## 二、当前能力与缺口

### 2.1 已具备

| 能力 | 现状 |
|---|---|
| 未读采集 | `unread-messages` 打开每个未读会话，保存快照、消息、决定 |
| 人工待办 | `workflow_decisions(decision_type='hr_followup', action_result='pending')`，含 `message_key / original_question / evidence / intent / sub_intents / reason_codes / missing_fact_keys / suggested_reply` |
| 待办计数 | `records.pending_hr_followup_count()`，输出字段 `human_tasks_pending` |
| 定位 | B3 `locate_conversation`（列表、只读翻页）、`open_conversation`（当前视口唯一打开）、`read_conversation`、`locate_message`（聊天当前视口） |
| 发送 | `send_text` 全文输入核验、只点一次、新增出站核验、unknown 不重放 |
| 回复审计 | `hr_reply` 预留/结果，按入站 `message_key` 去重 |

### 2.2 缺口

- 没有明细读取接口：只有待办计数，没有列表和详情。
- 没有待办生命周期：`hr_followup` 只有 `pending`，没有 `answered / dismissed / superseded`。
- 没有人工追加回复工作流：`hr_reply` 按入站键去重，同一入站不能再发第二条。
- 没有清理联动：`cleanup --delete` 不检查待办，超期会话可能带着待办被删。
- 没有“人工已在手机上回复”的识别。
- 数据库没有可靠未读标志：`hr_conversations.last_read_at` 从不更新，旧 `vw_pending_conversations` 不等于手机未读。

### 2.3 2026-12-10 身份改动

- `ConversationRef.stable_id` 已删除；`ref.message_id` 现在保存列表预览 `tv_msg` 的 SHA-256。
- 统一身份：公司 + 联系人；无公司时为联系人 + 预览哈希；职位不参与身份。
- `open_conversation` 已删除 company/job 前置 guard；`_open_pending_conversation` 可用“联系人 + 预览哈希”继续。
- 对 inbox 的影响：无公司会话可以定位，但预览随新消息变化，身份和会话键会变，详见第十二节。

## 三、总体设计

```text
unread-messages（设备只读采集）
        -> SQLite：hr_conversations / hr_messages / workflow_decisions
                -> inbox list / show（只读库，不碰设备）
                -> inbox verify（设备只读：定位、打开、读取）
                -> inbox reply（设备：发送一次）
                -> inbox dismiss（只写库，不发送）
```

原则：

- inbox 是数据库读模型，不是手机未读的实时镜像。
- 设备动作只发生在 `verify` 和 `reply`；`list/show/dismiss` 不碰设备。
- 发送复用现有未读回复的机械安全合同：全文核验、单击一次、unknown 即停、不重放。
- `workflows.monitor` 和日志只写计数、状态、不可逆短哈希，不写聊天正文。

### 3.1 总体流程图

```mermaid
flowchart LR
    PHONE["手机 BOSS 未读"] -->|"unread-messages：设备只读采集"| DB[("SQLite 九表")]
    DB --> LIST["inbox list / show<br/>只读库，不碰设备"]
    LIST -->|"需要人工"| VERIFY["inbox verify<br/>设备只读核对"]
    VERIFY -->|"可以回复"| REPLY["inbox reply<br/>发送一次"]
    VERIFY -->|"关闭或无法处理"| DISMISS["inbox dismiss<br/>只写库"]
    REPLY --> DB
    DISMISS --> DB
    DB --> CLEAN["cleanup --delete<br/>删除前跳过 pending"]
```

`unread-messages` 是唯一同步入口；inbox 自己不扫未读。`list/show` 只读库，`dismiss` 只写库，只有 `verify/reply` 碰设备。

## 四、Inbox 数据模型

### 4.1 item 粒度

- 一个 item 对应一个会话，内部指向该会话最新待处理的 `message_key`。
- item 标识优先用最新 pending `hr_followup` 的 `subject_key`（即 `message_key`）；没有待办时用 `conversation_key`。
- 展示字段：联系人、公司、职位、最后入站、最后出站、最后观察时间、`intent`、`reason_codes`、缺失事实键、建议草稿、是否已发等待话术。

### 4.2 状态

| 状态 | 推导条件 | 含义 |
|---|---|---|
| `needs_review` | 有 pending `hr_followup`，目标入站后没有已核验答复 | 需要人工回 |
| `holding_sent` | 同上，且已核验等待话术已发送 | 已先安抚，仍待人工答 |
| `auto_replied` | 最新决定 `response_mode=draft`，且有核验新增出站 | 已自动回 |
| `no_reply` | 最新决定 `response_mode=none` | 无需回 |
| `reconcile` | 发送或动作结果为 `unknown` / `pending` | 待核对，禁止重发 |
| `missing` | `verify` 完成扫描仍 `not_found` | 会话可能已不存在，保持待办 |
| `ambiguous` | 列表或聊天多命中，无法唯一确认 | 不猜，等人工选择 |
| `closed` | 待办已 `answered` 或 `dismissed` | 归档 |
| `superseded` | 目标入站后出现新的 HR 入站 | 旧问题已过期，需重新同步 |

### 4.3 待办生命周期

`hr_followup` 的 `action_result` 扩展为：

```text
pending -> answered | dismissed | superseded
```

- `answered`：人工答复已核验发送，或核对到“未记录的新出站”证明已在手机上回复。
- `dismissed`：用户显式关闭，不发送。
- `superseded`：同一会话出现更新入站，旧待办由新待办接管。

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> answered: 人工答复已核验发送
    pending --> dismissed: 用户显式关闭
    pending --> superseded: 出现更新入站
    answered --> [*]
    dismissed --> [*]
    superseded --> [*]
```

`missing / ambiguous / unverified / closed` 是展示状态，不写入 `action_result`；持久状态只有上图四种。

`decision_value.state` 同步写入相同状态；读取以 `action_result` 为准，`state` 只作镜像，避免两处矛盾。审计字段使用 `action_taken`、`action_at`、`authorization_note`（`human_confirmed` / `dismissed` / `superseded`）。

### 4.4 无公司会话的归并

预览哈希会随新消息变化，同一个无公司 HR 可能产生多条 `boss:message:<hash>` 会话。inbox 的处理：

- 展示层按“公司 + 联系人；无公司时仅联系人”归并，同一联系人归为一组，组内列出各自最后观察时间和最新待办。
- 归并只影响展示，不合并数据库行，不改写历史会话键。
- 任何状态变更只作用于被选中的具体 `message_key` / `followup`，不做整组合并。

### 4.5 范围与过滤

- 默认：所有有消息记录的会话，按最后观察时间倒序。
- `--needs-review`：只看 `needs_review / holding_sent / reconcile / missing / ambiguous`。
- `--status`、`--since`、`--limit`、`--run <operation_id>` 可选。
- 输出包含 `data_asof`（最近观察时间）和“数据来自上次同步，非手机实时未读”的说明。

## 五、定位与核对合同

### 5.1 定位顺序

1. 确认页面：不是消息列表时先 `open_messages`；有筛选时先记录并清除，核对结束后按原状态恢复。筛选合同复用未读工作流，不另写一套。
2. 调 `locate_conversation(ref)`：
   - `found`：用当前视口 `open_conversation` 打开，再读聊天。
   - `ambiguous`：不挑一条，标 `ambiguous`，保持 `pending`。
   - `not_found` 且 `budget_exhausted=True`：标 `unverified`，保持 `pending`。
   - `not_found` 且扫描已走完：标 `missing`，保持 `pending`，不自动关闭。
   - `unsupported_page`：整批停止，保留现场，item 不变。
3. 无公司且预览哈希未命中：退化为“联系人 + 全列表唯一命中”的定位兜底；只有全部视口累计唯一命中才继续，否则 `ambiguous`。
4. 打开后 `read_conversation`，必要时 `locate_message` 按 `message_key` 或正文核对目标入站。

### 5.2 核对判据

- 目标入站仍在当前尾部上下文。
- 目标入站之后没有更新的 HR 入站；有则标 `superseded`，要求重新同步，不发送旧答复。
- 目标入站之后没有“我们未记录的新出站”：
  - 有：说明已在手机上手动回复，可标 `answered`，写审计；不发送。
  - 没有：保持 `needs_review`，允许人工回复。
- 无法确认任何一项：保持 `pending`，标 `unverified`，不发送。

### 5.3 已知边界

- 列表只保留约 30 天，更早会话可能 `not_found`。
- 打开会话会消耗手机未读角标。
- 同名联系人、同公司同名联系人必须全局唯一；否则 `ambiguous`。
- 手动打开兜底：用户可在手机上打开目标聊天，`inbox verify` 只读当前聊天，按联系人和目标消息内容核对。

### 5.4 verify 流程图

```mermaid
flowchart TD
    START["inbox verify item"] --> PAGE{"当前是消息列表？"}
    PAGE -->|"否"| OPEN["open_messages"]
    OPEN --> PAGE
    PAGE -->|"是"| FILTER{"有筛选？"}
    FILTER -->|"是"| CLEAR["记录并清除筛选"]
    FILTER -->|"否"| LOCATE["locate_conversation ref"]
    CLEAR --> LOCATE
    LOCATE --> STATUS{"status"}
    STATUS -->|"found"| OPENCHAT["open_conversation + read_conversation"]
    STATUS -->|"ambiguous"| AMB["标 ambiguous，保持 pending"]
    STATUS -->|"not_found 且 budget_exhausted"| UNV["标 unverified，保持 pending"]
    STATUS -->|"not_found 且扫描完成"| MISS["标 missing，保持 pending"]
    STATUS -->|"unsupported_page"| STOP["整批停止，保留现场"]
    OPENCHAT --> TARGET{"目标入站仍是最新？"}
    TARGET -->|"否，有新入站"| SUP["标 superseded，要求重新同步"]
    TARGET -->|"是"| OUT{"目标入站后有未记录出站？"}
    OUT -->|"有"| ANS["标 answered，answered_external"]
    OUT -->|"无"| READY["可人工回复"]
    AMB --> RESTORE["恢复原筛选"]
    UNV --> RESTORE
    MISS --> RESTORE
    SUP --> RESTORE
    READY --> RESTORE
    RESTORE --> END["输出单行脱敏 JSON"]
    STOP --> END
```

无公司且预览哈希未命中时，`LOCATE` 退化为 contact-only 全列表唯一扫描；只有累计唯一命中才继续。

### 5.5 verify 时序图

```mermaid
sequenceDiagram
    participant U as 用户
    participant CLI as cli inbox verify
    participant DB as SQLite
    participant A as BossActions
    participant D as 手机
    U->>CLI: inbox verify item
    CLI->>DB: 读取 item、followup、目标消息
    DB-->>CLI: 身份、message_key、状态
    CLI->>A: open_messages，记录并清除筛选
    A->>D: ADB 读取与导航
    D-->>A: 页面与 XML
    CLI->>A: locate_conversation ref
    A->>D: 列表读取或滚动
    D-->>A: 列表视口
    A-->>CLI: found / ambiguous / not_found
    alt found
        CLI->>A: open_conversation ref
        A->>D: 点击一次
        D-->>A: 聊天页
        CLI->>A: read_conversation，必要时 locate_message
        A->>D: 读取聊天视口
        D-->>A: 消息尾部
        A-->>CLI: 会话与目标消息
        CLI->>CLI: 核对最新入站与新出站
    end
    CLI->>DB: 写 missing / ambiguous / unverified / answered
    CLI->>A: 恢复原筛选
    CLI-->>U: 单行脱敏 JSON
```

## 六、人工回复发送合同

### 6.1 授权与文本

- `inbox reply` 命令本身即本条授权；不增加逐条二次确认。
- 文本通过 `--text-file` 传入，拒绝空文本。
- 按用户原文发送，不追加、不改写；`inbox show` 显示当前披露配置，由用户决定措辞。

### 6.2 去重与记录

- 新增 `decision_type='hr_followup_reply'`，`subject_type='message'`，`subject_key=message_key`。
- 与现有 `hr_reply` 分开，避免“每个入站最多一次”挡住人工追加答复。
- 发送前先预留 `reserved`，成功后写核验 outbound；`unknown` 只记录，不重放。

### 6.3 关闭范围

- 一次人工回复关闭该会话截至最新入站的所有 pending `hr_followup`，记为 `answered`。
- 同一会话更早片段的待办记为 `superseded`。
- 每条待办保留原有问题、证据和审计，不删除。

### 6.4 发送前条件

- `verify` 的核对全部通过。
- 目标会话身份一致：公司 + 联系人，或无公司时的联系人 + 预览哈希。
- 目标入站仍是最新入站。
- 没有未决或 `unknown` 的发送。
- `send_text` 全文输入核验、只点击一次；结果未知立即停止。

### 6.5 设备互斥

- 同一时间只允许一个设备工作流。
- `inbox verify/reply` 与 `unread-messages`、`cleanup` 串行；复用现有图动作锁或 CLI 层互斥。
- 运行中发现设备被其他工作流占用时停止，不等待、不抢占。

### 6.6 reply 时序图

```mermaid
sequenceDiagram
    participant U as 用户
    participant CLI as cli inbox reply
    participant DB as SQLite
    participant A as BossActions
    participant D as 手机
    participant M as monitor
    U->>CLI: inbox reply item --text-file
    CLI->>DB: 读取 item、pending followups、文本
    CLI->>A: locate_conversation + open_conversation
    A->>D: 列表读取、点击一次
    D-->>A: 聊天页
    CLI->>A: read_conversation，必要时 locate_message
    A->>D: 读取聊天尾部
    D-->>A: 消息尾部
    A-->>CLI: 当前会话与目标入站
    CLI->>CLI: 核对身份、最新入站、未记录出站、未决发送
    alt 核对通过
        CLI->>DB: reserve_hr_followup_reply reserved
        CLI->>A: send_text 文本
        A->>D: 输入并点击发送一次
        D-->>A: 输入已消耗、新增出站
        A-->>CLI: performed / unknown
        alt performed
            CLI->>DB: 写核验 outbound
            CLI->>DB: followup answered，旧片段 superseded
        else unknown
            CLI->>DB: 写 unknown，保持 pending
            CLI->>M: 记录 unknown，不含正文
            Note over CLI: unknown 即停，不重放
        end
    else 核对失败
        CLI->>DB: 标 unverified 或 stale，不发送
    end
    CLI-->>U: 单行脱敏 JSON
```

`reply` 发送前重新核对，不信任上一次 `verify` 的结果。

## 七、清理联动

- `cleanup --delete` 在派发删除前查询该会话是否存在 pending `hr_followup`。
- 存在则跳过，计数 `skipped_pending_followup`，不删除。
- 查询使用同一身份规则：公司 + 联系人；无公司时联系人 + 预览哈希。
- 身份无法完整匹配但联系人相同：保守跳过，不删除。
- 其他清理规则、筛选清除、先审计后删除、unknown 停止均不变。

## 八、CLI 合同

| 命令 | 阶段 | 作用 |
|---|---|---|
| `python -m cli inbox list [--status ...] [--needs-review] [--since ...] [--limit N] [--run ID] [--format text\|json]` | 1 | 只读清单，不含正文 |
| `python -m cli inbox show <item>` | 1 | 显示原问题、上下文、原因码、建议草稿 |
| `python -m cli inbox dismiss <item> --reason TEXT` | 2 | 关闭待办，不发送 |
| `python -m cli inbox verify <item> [--serial SERIAL]`、`--all` | 3 | 设备只读核对 |
| `python -m cli inbox reply <item> --text-file PATH --serial SERIAL` | 4 | 发送一条人工答复 |
| `python -m cli inbox export --needs-review [--out PATH]` | 5 | 导出 Markdown 处理单 |
| `python -m cli inbox apply PLAN [--serial SERIAL]` | 5 | 按处理单逐条发送 |

输出约定：

- `list`：单行 JSON 或表格，只含身份、状态、原因码、时间，不含正文。
- `show`：唯一允许向 stdout 输出聊天正文的命令。
- `verify/reply/dismiss`：单行脱敏 JSON，含 item、状态、计数、`operation_id`，不含正文或绝对路径。
- 退出码：0 表示本次动作完成；失败非 0；`unknown` 非 0 且保留现场。
- `export` 写入 `data/inbox/`（忽略目录），不提交 Git。

## 九、记录与查询接口

`database/queries.py`（只读）：

```python
list_inbox_items(conn, *, status=None, needs_review=False, since=None, limit=None, operation_id=None)
get_inbox_item(conn, item_id)
pending_followups_for_conversation(conn, conversation_key)
has_pending_followup_for_ref(conn, ref)
```

`workflows/records.py`（写）：

```python
resolve_hr_followup(ctx, decision_id, *, result, note)
reserve_hr_followup_reply(ctx, message_key, followup_id)
record_hr_followup_reply_result(ctx, decision_id, result, *, evidence=None)
mark_followup_superseded(ctx, decision_id, *, reason)
```

约束：

- 不新增表、列或迁移。
- 所有状态写入使用现有事务和 `BEGIN IMMEDIATE` 预留语义。
- 查询接口不返回正文给 `list`；正文只由 `show` 按 item 读取。
- `has_pending_followup_for_ref` 只返回布尔和计数，不返回问题正文，供清理批次使用。

## 十、分阶段实施

| 阶段 | 内容 | 验收 |
|---|---|---|
| 1 | `list/show` 读模型与 CLI | 合成库：状态推导、无公司归并、正文只出现在 `show` |
| 2 | 生命周期、`dismiss`、清理联动 | 合成库：`pending -> answered/dismissed/superseded`；清理跳过计数 |
| 3 | `verify` 设备只读核对 | 合成设备：`found/ambiguous/not_found/budget_exhausted/missing` 分流；真机单会话核对 |
| 4 | `reply` 发送闭环 | 合成设备：全文核验、一次点击、unknown 即停、去重；真机单条 |
| 5 | `export/apply` 批量（可选） | 文件往返、逐条发送、unknown 停止、剩余项保持 pending |

阶段 1–2 不碰设备，可先行离线实现；阶段 3–5 必须真机验收，离线全绿不算通过。

### 10.1 编排任务与依赖

以下为实施任务拆分，均为待执行；任务完成只表示相应交付完成，实机验收状态单独记录。表中的新模块路径为拟定落点，实施时先复用现有 helper。每个任务同时维护所涉及模块的 `AGENTS.md`。

| 任务 | 交付与主要修改范围 | 前置依赖 | 并行关系与完成依据 |
|---|---|---|---|
| T0 合同对齐 | 固定第九节查询/写接口、item 标识、状态推导、核对结果结构及任务文件归属；确认现有设备互斥可复用位置 | 无 | 先完成，其他任务据此接线；交付接口与字段清单，不启动设备 |
| T1 Inbox 查询 | `database/queries.py`：列表、详情、pending 查询、无公司展示归并；列表投影不含正文 | T0 | 可与 T2、T3 并行；以合成库检查状态、归并、过滤及正文边界 |
| T2 待办记录 | `workflows/records.py`：生命周期、人工回复预留/结果、关闭范围与逐条审计 | T0 | 可与 T1、T3 并行；以合成库检查事务、去重、unknown 保留及状态镜像 |
| T3 设备核对 | 拟建 `workflows/boss/inbox_verify.py`：定位、联系人兜底、目标入站/新出站核对、筛选恢复；复用或补齐第 6.5 节设备互斥能力 | T0 | 可与 T1、T2 并行开发；只依赖 T0 数据结构，离线使用合成输入；真实查询接线在 T7 汇合 |
| T4 本地 CLI | 拟建 `cli/commands/inbox.py`，由本任务统一修改 `cli/main.py` 路由；先完成 `list/show/dismiss` 参数、输出与错误处理 | T1、T2 | 可与 T3、T5、T6 并行；本阶段不接设备，检查 show 正文例外及其他输出脱敏 |
| T5 清理联动 | `workflows/boss/message_cleanup.py`：删除前查询 pending，跳过并计数；身份不完整时按第七节处理 | T1、T2 | 可与 T3、T4、T6 并行；检查有 pending 零删除、无 pending 原行为及计数 |
| T6 人工回复 | 拟建 `workflows/boss/inbox_reply.py`：复用 T3 每次重新核对，调用 T2 预留与结果记录，复用 `send_text` | T1、T2、T3 | 可与 T4、T5 并行；检查一次发送、重复请求、unknown 不重放及关闭范围 |
| T7 汇合集成 | 串行接入 `verify/reply` CLI、设备互斥入口和 monitor；同步使用说明与模块索引，完成跨模块离线检查 | T1–T6 | 由一个集成人处理公共入口；交付可运行 CLI、实际检查结果和未测项 |
| T8 实机验收 | 上游未读同步、单条 verify、单条 reply、pending 清理保护及第十一节场景 | T7；上游未读实机前置条件具备 | 全程串行；记录真实结果、失败和未测项，按项目阶段验收约定推进 |
| T9 可选批量 | `export/apply` 文件往返、逐条处理与中断恢复 | T8 单条回复通过；用户确认纳入范围 | 后续独立任务，当前不派发，不阻塞首版 T0–T8 |

### 10.2 可以并行的批次

1. **第一批：T0 单独完成。** 先固定共享接口和结果结构，避免各任务分别解释身份、待办和状态。
2. **第二批：T1、T2、T3 可并行。** 查询、记录和设备核对分别由一个任务负责；T3 此时只做代码与合成核对，不操作真实设备。
3. **第三批：T4、T5 可在 T1、T2 完成后并行启动。** 若 T3 尚未结束，它可继续并行；T6 等 T3 完成后加入，可与尚未完成的 T4、T5 并行。
4. **第四批：T7 统一汇合。** 所有依赖交付并审阅后，再由集成人顺序接线与检查。
5. **第五批：T8 串行实机。** 先确认未读同步能提供真实数据，再核对 verify，再验证单条 reply 和清理保护；每阶段报告结果并按项目约定等待用户验收后推进。
6. **后续：T9。** 单条闭环实机通过且范围确认后另行安排。

```mermaid
flowchart TD
    T0["T0 合同与文件归属"] --> T1["T1 查询"]
    T0 --> T2["T2 记录"]
    T0 --> T3["T3 设备核对"]
    T1 --> T4["T4 本地 CLI"]
    T2 --> T4
    T1 --> T5["T5 清理联动"]
    T2 --> T5
    T1 --> T6["T6 人工回复"]
    T2 --> T6
    T3 --> T6
    T3 --> T7["T7 串行汇合集成"]
    T4 --> T7
    T5 --> T7
    T6 --> T7
    T7 --> T8["T8 串行实机验收"]
    UP["上游未读实机前置条件"] --> T8
    T8 --> T9["T9 可选批量：确认范围后启动"]
```

### 10.3 必须串行的操作与共享文件

- 并行指开发任务可以同时推进；同一台手机的 `verify/reply/unread-messages/cleanup` 始终串行，真实发送、删除和现场恢复也由同一个设备执行端负责。
- `database/queries.py` 由 T1 负责，`workflows/records.py` 由 T2 负责，其他任务通过接口使用；需要调整接口时先回到 T0 清单同步，再由文件负责人修改。
- T4 统一维护 Inbox CLI 和路由；T3、T6 提供工作流入口，不同时改 CLI 公共文件。T7 接手后统一接入设备命令及跨工作流互斥入口。
- T5 负责清理工作流；设备互斥若涉及该文件，由 T7 在 T5 交付后接线，避免两个任务同时编辑。
- 同一份 `AGENTS.md`、README 或公共导出文件需要多人修改时，由对应文件负责人汇总；汇合、冲突处理和最终检查顺序执行。
- 离线任务各用独立合成库和本机临时证据目录，不共享 SQLite 连接或正式业务库。每项交付记录修改文件、检查结果、已知限制和未测项，供 T7 核对。

## 十一、验收矩阵

离线合成：

- 有公司、无公司、同名联系人、预览变化前后、多 pending 同会话。
- `needs_review / holding_sent / auto_replied / no_reply / reconcile / missing / ambiguous / superseded` 各自推导。
- `list` 不含正文；`show` 含正文；monitor/journal 不含正文。
- 清理：有 pending 跳过、无 pending 正常、身份不完整保守跳过。
- 回复：预留一次、重复请求拒绝、unknown 不重放、关闭范围正确。

真机：

- 一个 `needs_review`：`verify` 定位成功、`show` 正确、`reply` 发送一次并核验、待办变 `answered`、再次运行不重发。
- 一个 `not_found`：保持 pending，标 missing。
- 一个 `holding_sent`：显示已发等待话术，人工答复后关闭。
- 一个无公司会话：预览哈希命中或兜底定位成功；预览变化后按归并展示。
- 清理：带 pending 的会话不被删除。

通过标准：每个场景有独立证据；没有真机结果时只报告“离线通过、未实机”，不宣称 inbox 整体通过。

## 十二、风险与限制

1. **预览哈希会变**：无公司会话在 HR 发新消息后身份和会话键变化；已用展示归并和 contact-only 定位兜底，但历史会分裂成多条会话记录。
2. **上游未实机验收**：`unread-messages` 本身尚未真机通过，inbox 的真实数据依赖它。
3. **数据库没有未读标志**：inbox 只能表示“上次同步采集到的会话”，不能声称手机实时未读。
4. **列表约 30 天**：更早会话可能无法定位，只能 `missing`。
5. **同名联系人**：无公司或同公司同名时必须全局唯一，否则只能人工打开。
6. **设备串行**：inbox 与未读、清理不能并发。
7. **正文输出**：只有 `show` 和 `data/inbox/` 处理单包含正文；日志、monitor、JSON 结果不含正文。
8. **一个待办一次回复**：多段追问不在本期。
9. **清理联动改变现有行为**：带待办的会话不再删除，用户已确认。
10. **不做画像回填**：人工答复只发送和记录，不自动提升可答事实。

## 十三、已确认事项

- `inbox list` 不显示正文，`inbox show` 显示正文（stdout 明确例外）。
- `not_found` 不自动关闭：保持 `pending`，标 `missing`。
- `cleanup --delete` 跳过有 pending 待办的会话。
- 一次人工回复关闭该会话所有 pending，旧片段标 `superseded`。
- 人工回复按原文发送，不追加 AI 披露。
- 默认：`unknown` 即停不重放、一个待办只回一次、`--text-file`、只 BOSS、筛选恢复复用、`dismiss` 收尾。
- 无公司会话：展示按联系人归并；定位允许预览哈希未命中时退化为 contact-only 全局唯一扫描。
- 职位只作展示和诊断字段，不参与会话身份。

## 十四、仍待确认

- `export/apply` 批量处理是否纳入首版，或等单条 `reply` 实机通过后再做。
- `inbox list` 默认是否展示 `auto_replied / no_reply`，还是默认只看待人工、用 `--all` 看全部。

## 十五、与现有文档的关系

- 未读采集与语义合同见 `BOSS直聘_未读消息工作流_实施计划.md`。
- B3 定位/打开/发送动作合同见 `BOSS直聘_第二层业务动作_设计说明.md` 和 `actions/boss/AGENTS.md`。
- 清理联动见 `BOSS直聘_消息清理工作流_实施计划.md`；本方案只增加“跳过 pending 待办”，不改变其他清理规则。
- 运行监控见 `工作流运行监控诊断实施方案.md`；inbox 只复用其 journal 与脱敏字段。

## 十六、实施接口清单

本节固定 T1–T7 使用的首版合同。它只细化既有决定，不扩展业务范围。T0 不实现运行时代码；实施任务不得据此改九表结构、恢复 `ConversationRef.stable_id`，或增加逐条确认、默认只读等额外门槛。

### 16.1 item 标识与查找

- `item_id` 是可直接序列化的字符串：有 pending `hr_followup` 时取该条最新待办的 `subject_key`（其值为目标入站 `message_key`）；没有 pending 待办时取 `conversation_key`。同会话多个 pending 时按目标入站时间、再按 decision `id` 倒序选最新一条作为该会话列表 item；历史待办仍可由 `pending_followups_for_conversation` 读取和逐条结清。
- 具体待办变更始终使用 `followup_id`（`workflow_decisions.id`）定位，不以联系人、公司、展示组或可变预览哈希做写入键。`get_inbox_item(item_id)` 只接受上述精确 key：先按 pending 待办 `subject_key` 命中，再按 `conversation_key` 命中；均无命中返回 `None`。若同一字符串同时指向不同会话的待办和会话，则报 `inbox_item_id_ambiguous`，不得猜选。
- `ConversationRef.message_id` 是 B3 列表预览的 SHA-256 定位值；它不等于 `Message.message_id`（聊天消息观察 ID）、数据库 `HRMessage.message_key` 或 `conversation_key`。会话身份仍遵守第二节：有公司用公司+联系人，无公司用联系人+预览哈希；职位只展示，不参与身份。
- 无公司旧记录没有可用预览哈希时，不生成占位值、不回填或改写历史 `conversation_key`，也不把联系人归并结果当成写入身份。展示仍按联系人归组；verify 只能走第 5.1 节 contact-only 全列表扫描且要求唯一命中，否则返回 `ambiguous`。

### 16.2 查询投影和状态优先级

`list_inbox_items` 返回 `list[dict[str, JSONValue]]`；每行只含以下 JSON 可序列化字段：`item_id: str`、`conversation_key: str`、`message_key: str | null`、`followup_id: int | null`、`contact_name/company/position: str | null`、`last_inbound_at/last_outgoing_at/last_observed_at: str | null`、`intent: str | null`、`reason_codes: list[str]`、`missing_fact_keys: list[str]`、`waiting_message_sent: bool`、`status: InboxStatus`、`resolution: str | null`。列表不返回聊天正文、原问题或 `suggested_reply`。同一无公司联系人归组仍只是展示行为；不改变返回行对应的单个数据库会话。

`get_inbox_item` 命中时返回 `InboxItemDetail`：包含列表投影字段，并增加 `original_question: str | null`、`context: list[{message_key: str | null, direction: str, message_type: str, content: str | null, observed_at: str | null}]`、`suggested_reply: str | null`、`decision_evidence: dict[str, JSONValue]`；只由 `show` 向 stdout 展示正文。上下文只用已有库内记录，不调用设备。

其余查询返回：`pending_followups_for_conversation` 仅返回 `action_result='pending'` 的待办，按目标入站时间升序、再按 decision `id` 升序，类型为 `list[PendingFollowup]`；每项含 `followup_id, message_key, action_result, decision_value, action_taken, action_at, created_at, updated_at`，其中 `decision_value` 解码为 JSON 对象；`has_pending_followup_for_ref` 返回 `{has_pending: bool, count: int}`，不返回正文。SQLite 时间按 schema 原值字符串返回；`since` 使用同一格式做闭区间下界过滤。

状态按下列优先级从上到下取第一个匹配项，避免同时出现多个展示状态：

1. 待办 `action_result='superseded'`：`superseded`。
2. 待办 `action_result` 为 `answered` 或 `dismissed`：`closed`；`resolution` 优先取结构化 `decision_value.resolution`，缺省回退 action_result，供 list/show 区分；外部已答为 answered_external，普通答复为 answered，关闭为 dismissed，不解析 note 前缀。终态不因后续新入站回退。
3. 仍为 `pending` 的待办，其目标入站之后出现更新 HR 入站：`superseded`，并由 T2 记录该生命周期变化。
4. 同会话存在以下任一未决动作时显示 `reconcile`，不允许发送或当作外部已答关闭：消息键归属该会话的 `hr_followup_reply` 或 `hr_reply`，且 `action_result` 为 `pending/unknown`；或 `graph_action` 的 `subject_type='conversation'`、`subject_key=conversation_key`，且 `action_result` 为 `reserved/pending/unknown`。查询、人工回复预留和 reply 外部出站判定共用 `has_unresolved_inbox_send`；已完成或未执行的动作不算未决。
5. 最近一次 verify 的展示依据为 `missing`、`ambiguous` 或 `unverified`：显示该状态；这类结果不能覆盖持久待办终态。
6. 待办仍 `pending`，且目标入站后有经核验、尚无数据库记录的新人工出站：`closed`，resolution=`answered_external`。
7. 最新决定 `response_mode='draft'` 且存在核验自动出站：`auto_replied`。
8. 有 pending 待办，且目标入站后存在已记录、已核验的等待话术出站：`holding_sent`。
9. 有 pending 待办且以上均不匹配：`needs_review`。
10. 无 pending 待办时，最新决定 `response_mode='none'` 为 `no_reply`；否则为 `closed`。

所有状态都由上述数据库记录和本次 verify 结果推导；列表读取本身不刷新手机状态。对跨 operation 未解决的发送证据按第 3 项处理。

### 16.3 第九节八个函数的精确合同

以下签名为合同（类型可用现有 Python 标准类型表达，不新增业务表）。查询参数错误抛出 `InboxQueryError`，其 `reason` 使用列出的稳定码；命中缺失按各函数注明返回，不转成异常。

```python
list_inbox_items(
    conn: sqlite3.Connection, *, status: str | None = None,
    needs_review: bool = False, since: str | None = None,
    limit: int | None = None, operation_id: str | None = None,
) -> list[InboxItem]
```

`status` 只接受第 4.2 节的展示状态；`limit` 必须为正整数；`operation_id` 限定该 operation 下有消息或待办观察记录的会话；不传时不得隐式只列待办。错误码：`inbox_status_invalid`、`inbox_limit_invalid`、`inbox_since_invalid`、`inbox_operation_id_invalid`、`inbox_query_failed`。

```python
get_inbox_item(conn: sqlite3.Connection, item_id: str) -> InboxItemDetail | None
pending_followups_for_conversation(
    conn: sqlite3.Connection, conversation_key: str,
) -> list[PendingFollowup]
has_pending_followup_for_ref(
    conn: sqlite3.Connection, ref: ConversationRef,
) -> dict[str, bool | int]
```

精确查无 `item_id` 或 `conversation_key` 时分别返回 `None`、`[]`、`{has_pending: False, count: 0}`。参数/查询失败码：`inbox_item_id_invalid`、`inbox_item_id_ambiguous`、`inbox_conversation_key_invalid`、`inbox_ref_invalid`、`inbox_query_failed`。`has_pending_followup_for_ref` 按完整身份匹配；无公司 ref 必须同时有联系人和预览哈希，只有联系人时返回 `inbox_ref_identity_incomplete`，不能扩大为同名命中。

记录函数都在 `workflows/records.py` 的现有事务内操作，并返回 `bool`（是否新写入/状态实际改变）；幂等重复返回 `False`。业务拒绝抛出 `RecordError`，通过 `error.reason` 暴露稳定原因码。

```python
resolve_hr_followup(
    ctx: RunContext, decision_id: int, *,
    result: Literal['answered', 'dismissed'], note: str,
    external_outbound_keys: tuple[str, ...] | None = None,
) -> bool
reserve_hr_followup_reply(
    ctx: RunContext, message_key: str, followup_id: int,
) -> tuple[int, bool]  # (reply_decision_id, created)
record_hr_followup_reply_result(
    ctx: RunContext, decision_id: int,
    result: Literal['sent', 'unknown', 'not_performed'], *,
    evidence: VerifiedOutbound | None = None,
) -> bool
mark_followup_superseded(
    ctx: RunContext, decision_id: int, *, reason: str,
) -> bool
```

`resolve_hr_followup` 只允许 pending 转 `answered` 或 `dismissed`；`note` 是审计原因，不是用户回复正文。可选 external_outbound_keys 仅用于 answered，要求非空证据键元组；与状态变更同事务写入结构化 resolution=answered_external 和 external_outbound_message_keys，不传时保持旧调用行为。superseded 必须调用独立函数。原因码：`hr_followup_id_invalid`、`hr_followup_not_found`、`hr_followup_state_conflict`、`hr_followup_result_invalid`、`hr_followup_note_invalid`、`hr_followup_supersede_reason_invalid`、`hr_followup_reply_message_invalid`、`hr_followup_reply_target_mismatch`、`hr_followup_reply_already_reserved`、`hr_followup_reply_unresolved`、`hr_followup_reply_result_invalid`、`hr_followup_reply_evidence_required`、`hr_followup_reply_evidence_mismatch`、`hr_followup_reply_update_conflict`、`hr_followup_record_failed`。底层 SQLite 错误归一为 `hr_followup_record_failed`，不得把正文放进异常消息。

`VerifiedOutbound` 是纯数据证据对象：`message_key: str`、`conversation_key: str`、`platform: Literal['boss']`、`direction: Literal['outbound']`、`message_type: Literal['text']`、`content: str`、`observed_at: str`、`classification: Literal['new_outbound_verified']`。result=`sent` 必须提供此对象并在同一事务中写核验 outbound 与 reply 结果；`unknown`/`not_performed` 禁止提供。返回的 `bool` 不代表再次执行设备动作。

### 16.4 T3 verify 和 reply 工作流对象

T3 的输入不依赖 T1 查询函数实现：CLI/调用者先把已选 item 转成此值对象，再传给设备工作流。不得在 T3 内导入尚未完成的 `database.queries` Inbox API。

```python
InboxVerifyInput(
    item_id: str, conversation_key: str, message_key: str,
    followup_id: int, contact_name: str,
    company: str | None, preview_hash: str | None,
    serial: str, operation_id: str,
)
InboxVerifyResult(
    status: Literal['verified', 'missing', 'ambiguous', 'unverified', 'superseded', 'blocked'],
    reason_code: str | None, conversation_key: str,
    target_message_key: str, latest_inbound_message_key: str | None,
    unmatched_outbound_message_keys: list[str],
    read_scope: str | None, scan_complete: bool,
    budget_exhausted: bool, filter_restore: Literal['restored', 'failed', 'not_needed'],
    evidence_ref: str | None,
)
```

输入是不可变快照；`reply` 必须在本次调用内重新 verify，不可复用旧结果授权发送。`verified` 仅表示身份、目标入站和出站差异已核对，尚未发送。`missing` 只在列表扫描完整后给出；扫描预算耗尽为 `unverified`；重复候选为 `ambiguous`；更新入站为 `superseded`；unsupported page、筛选恢复失败或设备错误为 `blocked`/非零结果并保留现场。

展示依据 `missing / ambiguous / unverified` 写入该 followup `decision_value.verification` 中，字段为 `status, reason_code, observed_at, evidence_ref, scan_complete, budget_exhausted`，`action_result` 仍为 `pending`、`action_taken` 不变。`superseded` 是明确生命周期决定，可写 `action_result='superseded'`。失败和不确定证据不得改写 action 结果或伪造消息记录。

`InboxReplyInput` 字段为 `item_id, conversation_key, message_key, followup_ids, contact_name, company, preview_hash, serial, operation_id, text`；文本由 `--text-file` 原样载入。结果 `InboxReplyResult` 为 JSON 可序列化对象：`status: Literal['sent','unknown','not_performed','blocked']`、`reason_code: str | None`、`operation_id: str`、`reply_decision_id: int | None`、`outbound_message_key: str | None`、`answered_count: int`、`superseded_count: int`。不得返回文本或绝对路径。成功发送后，本会话截至最新入站的所有 pending followup 变 `answered`；对应更早入站片段变 `superseded`。`unknown` 只留待核对，不重放或关闭。

### 16.5 状态转移细节

- 同会话旧片段标 `superseded` 的精确定义：同一 `conversation_key` 下，目标入站时间早于已核验人工答复所对应的最新入站时间；该条 followup 仍是 `pending`。等于该最新入站的 pending followup 标 `answered`；成功回复一次后，对该会话截至本次核对的每条 pending 都逐条写入终态，不删除记录。
- 人工手机出站只在目标入站之后、方向为 outbound、类型为 text、完整尾部可读且能唯一关联到同一聊天时参与判定。已由 `hr_reply`/`hr_followup_reply` 的 `outbound_message_key` 记录的出站，以及采集记录中与 `pending_outgoing_text` 完全一致并有对应已核验自动/等待回复决定的出站，均是已记录回复，不能当作人工新增出站；其他已核验 outbound 才可作为 `answered_external` 证据。内容相同但无可关联的已记录决定时不单凭正文排除，结果为 `unverified`。
- UI 定位失败、列表多命中或读取范围不足只能作为展示依据保存；不新增 `hr_message`，不写 `action_result='missing'/'ambiguous'/'unverified'`，不改变 `action_taken`。只有确认新 HR 入站、核验人工答复、用户 dismiss 或本次 reply 发送成功，才分别写入相应业务记录/生命周期状态。

### 16.6 任务文件归属和集成点

| 任务 | 文件归属与接口约束 |
|---|---|
| T1 | 仅负责 `database/queries.py` 的四个查询及其返回投影；在 `database/AGENTS.md` 同步接口、测试索引。 |
| T2 | 仅负责 `workflows/records.py` 四个记录函数；在 `workflows/AGENTS.md` 同步持久化合同。 |
| T3 | 负责新建 `workflows/boss/inbox_verify.py`，只依赖 16.4 的值对象和 B3 actions；工作流函数接收 `serial` 并保持设备动作边界清楚，不自行把现有 action decision 锁声称为全设备锁；设备互斥由 T7 在 CLI 公共 dispatch 外围接入；同步 `workflows/boss/AGENTS.md`。 |
| T4 | 负责新建 `cli/commands/inbox.py`；同时负责 `cli/main.py` 的 `inbox` 子命令解析与 dispatch。T1/T2/T3 不改 CLI 公共路由。 |
| T5 | 负责 `workflows/boss/message_cleanup.py` 调用 `has_pending_followup_for_ref` 并跳过、计数；不改身份规则。 |
| T6 | 负责新建 `workflows/boss/inbox_reply.py`，只依赖 16.4 reply 对象、T3 每次重新核对、T2 reserve/result、既有 `send_text`。 |
| T7 | 唯一负责 verify/reply CLI 接线与全工作流设备互斥汇合：修改 `cli/main.py`（或它实际分派的单一公共入口）、在 `workflows/records.py` 增加同机 serial 级锁 helper 并从公共 dispatch 调用，以及 `cli/AGENTS.md`、`workflows/AGENTS.md`；串行接入 Inbox verify/reply、`unread-messages`、`cleanup`，日志复用现有 monitor 且只记计数/短哈希/状态。T7 不改查询/记录语义。 |

现有 `acquire_graph_action_hold(conn, decision_id)` 是 OS 文件锁，可跨同一主机的 CLI 进程，但其键是数据库路径下的单个 action decision；它不能互斥不同 decision、不同 workflow，也不按设备 serial 共享。它不是 6.5 所需的全设备互斥，不能宣称覆盖 `unread-messages` / `cleanup`。拟定的通用锁以规范化设备 serial 为键，作用域为同一台运行主机上的所有 CLI 进程；不同主机之间不共享本地文件锁，也不承诺跨主机设备排他。锁占用返回 `device_busy`，立即停止且不等待、不抢占；这是第 6.5 节已确认合同，不另增门槛。

T9 不实施，不创建 export/apply 接口；`inbox list` 首版默认遵循第 4.5 节“所有有消息记录会话”。第十四节关于未来偏好的待确认项原样保留，但默认范围偏好不阻塞 T0–T8。

## 十七、T7 离线汇合记录（2026-12-10）

- 基线先确认 T1–T6 均已整合至 ced78ae，收尾快进至 main 的 5d516bc；保留已删除旧文档的结果与引用清理。
- CLI 接入 `inbox verify ITEM|--all --serial SERIAL`、`inbox reply ITEM --text-file PATH --serial SERIAL`，默认总预算 90 秒，支持 `--max-seconds/--monitor/--quiet`；verify 复用 T3，reply 原样复用 T6 入口签名。正文和绝对路径不进入运行 JSON 或 journal，operation_id 与日志一致；`show` 保留唯一 stdout 正文例外。
- 公共 dispatch 使用 `records.acquire_device_hold(serial)`。锁跨同机 CLI 进程、工作树和业务库，覆盖 Inbox 核对/回复、未读、清理、新职位和聊天顶部入口；忙时记录 guard/summary 并立即 device_busy，不等待、不抢占。文件锁不是单 decision 锁，不改变九表；不同主机间排他未承诺。
- 协调端批准增加 `record_hr_followup_verification`，只更新 pending 的 verification 和 updated_at；其它键、subject/action 字段不变，终态不覆盖。成功 verified 替换旧展示依据；superseded 和外部已答使用既有生命周期入口。未知原因码、无效时间、绝对证据路径或父目录引用拒绝。
- 身份公式统一为 `database.queries.boss_conversation_key`；精确查询合同不变，清理另经 `cleanup_pending_followup_for_ref` 保留历史同联系人保护。删除 `_legacy_pending_followup_contacts` 后，合成旧 observed 键、无公司无预览、同名多个会话仍被保护；重复视口跳过计数只增一次。
- 审阅发现旧自动回复/会话图动作未决未统一阻断人工回复，协调端授权 T7 修复跨模块合同：投影、预留、reply 共用 `has_unresolved_inbox_send`。合成有公司及无公司两组分别覆盖 hr_reply pending/unknown、hr_followup_reply unknown、graph_action reserved/pending/unknown；有出站气泡时仍 reconcile，预留拒绝、reply 零设备调用、pending 不关闭；无 pending 投影也保持 reconcile，performed/not_performed 不误拦截。
- `monitor.SUMMARY_COUNTS` 的 unread/cleanup 已纳入 skipped_pending_followup，Inbox 新增核对、发送和结清计数；事件不写正文、联系人、文本文件路径或凭据。
- 协调端授权外部已答展示收口：resolve_hr_followup 可选 external_outbound_keys，在同一事务写结构化 resolution 和出站证据键；T6/verify 明确传入证据，不解析审计 note。list/show 展示 answered_external，普通 answered/dismissed 及旧调用保持兼容。verify --all 在两条核对之间返回消息列表，已验证连续两会话核对。
- 临时合成验证在忽略的 `data/t7-check/check.py`：15 个测试方法通过，含十状态投影、核对状态矩阵、无公司旧 payload 兜底与预览变化展示组、原文 CRLF 发送、旧/新待办关闭范围、外部已答结构化展示、unknown 审计不重放、跨进程六入口互斥、九表不变和输出脱敏。脚本及合成库不提交。检查脚本初次有 dataclass 位置参数与私有函数名称错误，修正检查脚本后通过，未据此修改生产规则。
- 三套回归：`python -m unittest discover -s tests -v` 为 472 方法通过；`python -m unittest discover -s tests/test_workflows -v` 为 48 方法通过；`python -m unittest discover -s tests/test_database -v` 为 6 方法通过。后两套属于主 discover 子集，不累加；本任务未新增、修改或删除已提交测试文件。
- 未操作真实手机、ADB、正式业务库、真实画像或真实模型；未做实机筛选恢复、实际输入法/网络发送、跨主机排他和约 30 天列表历史边界验证。T8 实机及 T9 export/apply 未实施，离线结果不代表 Inbox 或既有工作流整体实机通过。

## 2026-12-10 T8 实机验收（部分执行）

环境：1 台真机、正式业务库、真实视觉与语义模型；本地库 28 条会话。执行顺序与结果：

| 步骤 | 结果 |
|---|---|
| `doctor check` | 全绿（设备 1 台、schema 匹配、29 条可答事实） |
| `unread-messages --max-conversations 1 --no-authorize-delete-rejected` | 通过：discovered=1、opened=1、decisions=1、human_tasks_created=1；退出 `partial/conversation_limit_reached` |
| `inbox list` | 通过：仅清单字段，未返回 context/original_question/suggested_reply |
| `inbox verify` | 保守返回 `unverified/latest_tail_not_visible`（退出码 1），零副作用；随后 list 状态显示 `unverified`，证明展示依据落库与投影生效 |
| `inbox show` | 通过：`contains_chat_body=true`，含披露配置；该会话为 `human_review`，`suggested_reply` 为空 |
| `inbox reply` | 正确拦截：`not_performed/latest_tail_not_visible`，`sent=0`，未生成发送决定 |
| `inbox dismiss` | 通过：`dismissed=1`，list 显示 `closed/dismissed` |

发现缺陷（阻塞级）：一次被中断的未读批次会留下 `unread_discovery=pending`；此后每次运行都进入 `resume_pending`，因 `identity_mismatch` 整批暂停且计数全 0，既不扫描新会话也不放弃旧目标。需手工把该发现标为 `not_performed` 并关闭开放检查点才能继续；本次执行前已备份业务库到忽略目录 `data/backup/`。缺少的是“恢复失败应放弃该目标并继续扫描”的策略。

未通过/未测：正向 `verified` 未达成；真实 reply 发送未验证；cleanup 对 pending 待办的设备端跳过未验证；`--authorize-delete-rejected` 默认开启后的真实删除未验证；真实筛选恢复未验证。

结论：T8 部分通过，不构成 Inbox 或既有工作流整体实机验收通过。
