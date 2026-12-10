# BOSS直聘_消息Inbox工作流_实施计划

> 更新于 2026-12-10。状态：设计口径已确认，尚未实施。本轮只写文档，未改代码、未连接设备、未调用模型、未实机验收。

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
