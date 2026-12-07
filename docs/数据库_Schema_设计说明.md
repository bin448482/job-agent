数据库 Schema 设计说明

> 日期：2026-12-05  
> 状态：已设计，待实机验证  
> 范围：BOSS 直聘 + 猎聘，支持详细 trace、外部决策存储

## 一、设计原则

### 1.1 对标旧项目的改进

旧项目（android-job-application）采用 44 张表的完整生态，包含：
- 完整的心跳调度（`heartbeat_runs/rounds`）
- 多轮投递批次管理（`batch_jobs/batches`）
- 工作流状态与决策（`job_search_operations/stages` 等）
- HR 对话决策引擎（34 张 HR 相关表）

**新设计 job-agent** 的改进：

| 维度 | 旧项目 | job-agent |
|---|---|---|
| **核心职责** | 完整自动化投递系统 | 设备接口 + 可组合业务动作 |
| **表数量** | 44 张 | 12 张（核心） + 2 个视图 |
| **工作流管理** | 库内：Operation/Stage/Recovery | 外部：Orca Coordinator 负责 |
| **调度** | 库内：Heartbeat 轮次 | 外部：由 Codex/OpenCode 触发 |
| **决策引擎** | 库内 LLM 决策追踪 | 外部：用户/工作流提供决策 |
| **清理策略** | 库内：七天+拒绝例外 | 外部：用户决定 |

### 1.2 核心设计目标

1. **平台无关**：BOSS 直聘 + 猎聘，通过 `platform` 字段区分
2. **决策透明**：所有外部决策（用户/工作流）都存库，可审计
3. **详细可溯**：保留旧项目的 ADB/读屏/页面调用的完整 trace
4. **数据即记录**：不存工作流状态；数据库只记录"发生了什么"，不记录"应该做什么"

---

## 二、表结构详解

### 2.1 职位库（3 张表）

#### `jobs` - 职位主表

```
id (PK)              职位在本库的唯一编号
dedupe_key (UNIQUE)  平台+职位ID/规范化title+company 的 hash → 防重
platform             'boss' or 'liepin'
platform_job_id      平台原生职位 ID（如可得）
title, salary, company, location, recruiter
detail_text          完整 JD 文本
detail_complete      是否已完整采集（false 表示可能截断）
source_item          职位来源标记：'new_notice' / 'new_tab' / 'recommended' / 'manual'
first_seen_at        首次发现时间
last_seen_at         最后一次在列表中看到的时间
last_opened_at       最后一次点开详情的时间
continue_clicked_at   点击"继续沟通"或类似按钮的时间
communication_note   用户备注或决策说明
```

**设计说明**：
- `dedupe_key` 是唯一键，防止同一职位被重复插入
- `detail_complete` 用于标记"完整度"，不用于自动决策；工作流可选择读取不完整的 JD
- `source_item` 保留旧项目的分类，便于追踪职位来源渠道

#### `job_listing_aliases` - 职位列表别名

用于处理同一职位在不同列表页面可能显示为不同标题或公司名的情况。

```
alias_key (PK)       平台+规范化显示名 的 hash
listing_title        列表页显示的职位名
listing_company      列表页显示的公司名
platform
job_id (FK)          指向 jobs.id
```

#### `job_discoveries` - 职位发现记录

追踪职位在何时何处被发现，便于重放调试和理解职位流。

```
id (PK)
job_id (FK)
operation_id         本轮操作 ID（可选，若存在关联）
discovered_at        发现时间
source               'new_notice' / 'new_tab' / 'recommended' / 'manual'
```

---

### 2.2 HR 会话与消息（2 张表）

#### `hr_conversations` - 聊天会话主表

```
conversation_key (PK)   平台+稳定会话ID 或 contact+job 规范化标识
platform                'boss' or 'liepin'
contact_name            招聘者或公司名
company
position                 本次沟通关联的职位名
recruiter_id            平台原生 recruiter ID（如可得）
job_id (FK)             指向 jobs.id（若有关联）
last_intent             最后一条消息的意图
last_inbound_text       最后一条入站消息文本
last_outgoing_text      最后一条我方消息文本
last_outgoing_at
pending_outgoing_text   草稿消息（用户未发送的文本）
pending_outgoing_at
created_at
updated_at
last_read_at            最后一次读取会话的时间
```

**设计说明**：
- `conversation_key` 是稳定标识，不依赖行号或滚动位置；必须由平台 ID 或规范化内容生成
- 删除旧项目的 `followup_pending`、`followup_archived`、`last_intent`（作为工作流状态）；改为只记录"最后观察到的"值
- 保留 `pending_outgoing_text` 以支持草稿管理（用户决定是否清空、继续编辑或发送）
- `last_read_at` 用于判断"未读"，而不用依赖手机的未读角标

#### `hr_messages` - 消息记录表

```
id (PK)
message_key (UNIQUE)    平台+消息ID 或 规范化内容+时间戳 hash
conversation_key (FK)   指向 hr_conversations
platform                'boss' or 'liepin'
direction               'inbound' / 'outbound' / 'system' / 'unknown'
message_type            'text' / 'card' / 'image' / 'voice' / 'unknown'
content                 消息正文或类型摘要
classification          'job_offer' / 'question' / 'greeting' / 'rejection' / 'unknown'
reason_code             分类理由代码
observed_at             消息在手机上的时间（如可得）或发现时间
message_index           同会话内的消息序号（用于排序）
```

**设计说明**：
- 删除旧项目的 `processing_status`、`decided_by`、`reply_action`、`decided_at` 等工作流状态字段
- `message_type` 区分文本、卡片、图片等，支持旧项目未明确的消息类型
- `message_index` 用于保证消息顺序，不依赖行号
- `classification` 和 `reason_code` 可由规则或外部 LLM 填充，但不用于自动决策

---

### 2.3 决策与用户行为（1 张表）

#### `workflow_decisions` - 工作流决策记录

存储所有外部决策（Codex/OpenCode/用户）对本轮操作的选择。

```
id (PK)
operation_id            本轮操作 ID（foreign key to operation_records）
workflow_id             工作流标识（'handle_unread_hr' / 'new_job_batch' 等）
decision_type           'send_reply' / 'delete_conversation' / 'skip_job' / 'claim_job'
subject_type            'conversation' / 'job' / 'message'
subject_key             目标的稳定标识（conversation_key / job_id / message_key）
decision_value          JSON 格式决策内容（'{"reply_text": "...", "reason": "..."}'）
authorized              用户是否已明确授权
authorization_note      授权说明（'用户在第 N 轮确认'）
action_taken            是否已执行
action_result           执行结果（JSON：'{"status": "...", "error": "...", "evidence": "..."}'）
action_at               执行时间
created_at
updated_at
```

**设计说明**：
- 这张表是新设计的核心，完整记录"决策→授权→执行"的三段式生命周期
- `decision_value` 和 `action_result` 使用 JSON，便于存储复杂结构而无需新表
- `authorized` 标记用户是否已明确同意（防止未授权执行）

---

### 2.4 操作日志（1 张表）

#### `operation_records` - 本轮操作入口

每次工作流运行对应一条 record，作为所有 trace/decision 的入口。

```
operation_id (PK)      本轮操作 ID（UUID 或 timestamp+nonce）
platform               'boss' / 'liepin' / NULL（多平台）
workflow_id            调用的工作流 ID
worker_id              Orca worker ID（如存在）
started_at
ended_at
action_count           执行的动作数
decisions_count        外部决策数
final_status           'completed' / 'paused' / 'error' / 'unknown'
final_reason           结束原因或错误信息
error_detail
created_at
```

**设计说明**：
- `operation_id` 必须全库唯一，建议使用 `{timestamp}-{worker_id}-{nonce}` 格式
- 此表是查询入口，可快速定位某次运行的所有决策、动作和 trace

---

### 2.5 Trace 和设备调用（2 张表 + 1 个可选）

#### `trace_records` - 详细调用日志

记录所有 ADB、UI Automator、OCR、截图等设备交互。

```
id (PK)
trace_id                本次运行的 trace ID（所有 trace 共享此值）
operation_id            外层操作 ID（foreign key to operation_records，可选）
action_name             动作名：'inspect_page' / 'send_text' / 'read_job_detail' 等
device_call_type        'adb' / 'uiautomator' / 'screenshot' / 'ocr'
device_call_command     执行的完整命令
device_response         返回值或输出（可能较大）
status                  'success' / 'error' / 'timeout' / 'unknown'
error_code
error_msg
result_data             业务层返回的数据（JSON）
page_kind               页面分类：'首页' / '职位详情' / '聊天' 等
page_snapshot           页面 HTML 或简化描述（大对象）
executed_at
duration_ms             执行耗时（毫秒）
created_at
```

**设计说明**：
- 此表是旧项目详细 trace 的直接沿用，便于离线诊断和重放
- `trace_id` 相同的所有记录属于同一次运行，可还原完整调用链
- `page_snapshot` 可能较大（HTML），考虑定期压缩或迁移到文件系统

#### `page_snapshots` - 页面快照备份（可选）

用于离线诊断和视觉复核。

```
id (PK)
trace_id
operation_id
platform
page_kind
page_state_json         PageState 的 JSON 序列化
screenshot_path         本机截图路径（相对或绝对）
captured_at
created_at
```

**设计说明**：
- 可选表；若截图很多，考虑外存管理而不放数据库
- 保存完整 PageState 对象的 JSON，便于重放校验

---

## 三、视图与查询辅助

### 3.1 `vw_pending_conversations`

快速查询当前待处理的会话（有未读或待发消息）。

```sql
SELECT
    conversation_key,
    platform,
    contact_name,
    unread_inbound_count,
    pending_outgoing_text,
    last_read_at,
    updated_at
FROM vw_pending_conversations
ORDER BY updated_at DESC;
```

### 3.2 `vw_operation_summary`

查询某次操作的完整摘要。

```sql
SELECT
    operation_id,
    workflow_id,
    started_at,
    ended_at,
    decisions_made,
    actions_executed,
    trace_entries,
    final_status,
    error_detail
FROM vw_operation_summary
WHERE operation_id = ?;
```

---

## 四、关键设计决策

### 4.1 为什么删除 `heartbeat_runs/rounds`？

旧项目使用库内定时调度（心跳机制）。新设计让 Orca Coordinator 管理调度，业务表不需要存储"轮次"概念。

**风险**：若将来需要本机重放某轮调度，需要在外层（Orca 或工作流 metadata）记录，不在此表。

### 4.2 为什么删除 `batch_jobs/batches`？

旧项目把"20条一批"的策略写进库。新设计让工作流决定批量策略（可能是 20、50、100 条或全部）。

**代替方案**：工作流在 `workflow_decisions` 中记录"本轮要处理的职位集"。

### 4.3 `platform` 字段是否足够？

假设 BOSS 直聘和猎聘的核心数据结构相同（联系人、职位、消息），只需加 `platform` 字段区分。

**风险**：若两个平台的字段差异巨大，可能需要平台特定的表（如 `boss_jobs` / `liepin_jobs`）。**目前假设不需要。**

### 4.4 `conversation_key` 如何生成？

建议方案：
- BOSS：`boss#{recruiter_id}#{job_id}` 或 `boss#{contact_name}#{company}#{job_id}` 的 SHA256
- 猎聘：类似规则

**必须稳定**：同一会话即使手机重启、应用更新也要返回同一 key。

### 4.5 `trace_records` 的 `page_snapshot` 是否应该压缩？

大型项目通常外存 HTML；小型项目直接存库也可。建议：

- 若截图 < 100KB，直接存 JSON
- 若 > 100KB，存文件路径，文件保存在 `data/snapshots/{trace_id}/` 中

---

## 五、初始化与维护

### 5.1 初始化数据库

```bash
python scripts/init_database.py --db data/job_agent.sqlite3
```

此脚本通过 `database.queries.SCHEMA_PATH` 执行 `database/schema.sql` 中的所有 CREATE TABLE、索引和视图语句。

### 5.2 查看表结构

```bash
python -c "
import sqlite3
conn = sqlite3.connect('data/job_agent.sqlite3')
tables = conn.execute(\"SELECT name FROM sqlite_master WHERE type='table' ORDER BY name\").fetchall()
for (name,) in tables:
    cols = [c[1] for c in conn.execute(f'pragma table_info(\"{name}\")')]
    print(f'{name}: {cols}')
"
```

### 5.3 备份与迁移

因为设计不包含 TTL/清理策略，库会持续增长。建议：

- **周期备份**：每月备份一次 `data/job_agent.sqlite3`
- **归档旧数据**：超过 N 个月的 trace/snapshot 可迁移到归档库或删除
- **读写分离**（可选）：大型部署可搭建只读从库

---

## 六、数据隐私与安全

### 6.1 敏感字段

以下字段可能包含个人信息，需加密或脱敏：

- `hr_conversations.contact_name`
- `hr_conversations.recruiter_id`
- `hr_messages.content`
- `workflow_decisions.decision_value`（可能包含用户决策理由）

**建议**：
- 生产环境使用 SQLCipher 加密数据库
- 本机开发环境无需加密，但不要提交到 Git

### 6.2 凭据

**严格禁止**存储：
- ADB 连接凭据
- 用户账号密码
- API key 或 token

这些由运行环境（`opencode.json` 或 `.env`）管理，不写入业务表。

---

## 七、已知限制与后续

### 7.1 当前限制

- 不支持消息加密端到端
- `page_snapshot` 未考虑敏感内容过滤
- 不提供内置的数据导出（GDPR compliance）

### 7.2 后续改进

- **消息加密**：若需支持端到端加密，考虑在消息表加密层
- **数据导出**：实现 `export.py` 脚本，支持 CSV/JSON 导出
- **查询优化**：若查询变慢，考虑加分区（按 year/month）或分库

---

## 附录：与旧项目的映射表

| 旧项目表 | job-agent 对应 | 说明 |
|---|---|---|
| `jobs` | `jobs` | ✅ 沿用，改进字段 |
| `job_listing_aliases` | `job_listing_aliases` | ✅ 沿用 |
| `job_discoveries` | `job_discoveries` | ✅ 沿用 |
| `batch_jobs` / `batches` | ❌ 删除 | 工作流决定批量策略 |
| `heartbeat_runs` / `heartbeat_rounds` | ❌ 删除 | Orca 管理调度 |
| `hr_conversations` | `hr_conversations` | ⚠️ 改进，删除工作流状态 |
| `hr_messages` | `hr_messages` | ⚠️ 改进，删除决策字段 |
| `hr_action_events` | ❌ 删除 | 只记结果，不记决策路径 |
| `hr_cleanup_ledger` | ❌ 删除 | 清理策略由外部决定 |
| `hr_followup_pending` 等 | ❌ 删除 | 通过动作返回值承载 |
| `job_search_operations` / `job_search_stages` | `operation_records` / `workflow_decisions` | ⚠️ 简化，外层由 Orca 管理 |
| `job_search_api_requests` | ❌ 删除 | 决策由工作流提供 |
| `job_search_recovery_requests` | ❌ 删除 | Orca 层面处理故障恢复 |
| （无） | `workflow_decisions` | ✨ 新增，记录外部决策 |
| （无） | `trace_records` | ✨ 新增，记录详细 trace |
| （无） | `page_snapshots` | ✨ 新增，页面快照备份 |

---

**下一步**：设计文档完成。建议用户：
1. 核查 `conversation_key` / `dedupe_key` 的生成策略
2. 确认 `page_snapshot` 的存储方案（库内 vs 文件系统）
3. 计划测试数据初始化与查询性能验证
