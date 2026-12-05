# 数据库模型与查询

本文是 `job-agent-quick-reference` skill 的数据库详细参考。`SKILL.md` 只保留表清单和最常用查询。

## 表与视图

9 个表 + 2 个视图：

| 表名 | 主键 | 用途 | 关键字段 |
|---|---|---|---|
| `jobs` | `id` | 去重后的职位列表 | dedupe_key, platform, platform_job_id, detail_complete |
| `job_listing_aliases` | `alias_key` | 职位别名映射 | job_id, listing_title, listing_company |
| `job_discoveries` | `id` | 职位发现记录 | job_id, operation_id, discovered_at, source |
| `hr_conversations` | `conversation_key` | 会话主表 | platform, contact_name, job_id, pending_outgoing_text |
| `hr_messages` | `id` | 聊天消息 | conversation_key, direction, message_type, classification |
| `operation_records` | `operation_id` | 工作流操作记录 | workflow_id, worker_id, final_status, action_count |
| `workflow_decisions` | `id` | 工作流决策 | operation_id, decision_type, subject_key, authorized, action_taken |
| `trace_records` | `id` | 设备/UI 操作追踪 | operation_id, action_name, device_call_type, status |
| `page_snapshots` | `id` | 页面截图与状态 | operation_id, page_kind, screenshot_path, captured_at |

视图：

- `vw_pending_conversations`：有未读消息或待发送草稿的会话。
- `vw_operation_summary`：操作汇总统计（决策数、动作数、追踪条目数）。

完整定义见 [`../../../database/schema.sql`](../../../database/schema.sql)，模型见 [`../../../database/models.py`](../../../database/models.py)。

## 导入

```python
from database.queries import (
    open_db, transaction,
    insert_model, update_model, delete_model,
    insert_job, insert_conversation, insert_message,
    insert_operation, insert_decision, insert_trace, insert_snapshot,
    list_jobs, get_pending_conversations, get_operation_summary,
)
from database import (
    Job, HRConversation, HRMessage, WorkflowDecision,
    OperationRecord, TraceRecord, PageSnapshot,
)
```

## 常用操作

### 创建职位

```python
from database import Job
from database.queries import open_db, transaction, insert_job

conn = open_db("data/job_agent.sqlite3")
with transaction(conn):
    job = Job(
        platform="boss",
        platform_job_id="12345",
        dedupe_key="boss_12345_bytedance",
        title="Python 工程师",
        company="字节跳动",
        salary="25K-35K",
        source_item="recommended",
    )
    job_id = insert_job(conn, job)
```

### 查询职位

```python
boss_jobs = list_jobs(conn, platform="boss", limit=10)
bytedance_jobs = list_jobs(conn, company_contains="字节", order_by="last_seen_at DESC")
complete_jobs = list_jobs(conn, detail_complete=True, limit=20)
```

### 待处理会话

```python
pending = get_pending_conversations(conn)
boss_pending = get_pending_conversations(conn, platform="boss")
```

### 操作汇总

```python
summary = get_operation_summary(conn, "op_20261205_001")
if summary:
    print(f"执行了 {summary['actions_executed']} 个动作")
```

## 典型场景

### 新职位批次

```python
page = actions.open_jobs("new_notice")       # B0；new_notice 入口待实现
jobs = actions.read_job_list()               # B1

for job_card in jobs.items:
    existing = list_jobs(conn, dedupe_key=job_card.dedupe_key)
    if existing:
        continue
    detail = actions.open_job(job_card.ref)
    job = Job(
        platform="boss",
        platform_job_id=job_card.platform_job_id,
        dedupe_key=make_dedupe_key(job_card),
        title=job_card.title,
        company=job_card.company,
        source_item="new_notice",
    )
    job_id = insert_job(conn, job)
    insert_model(conn, JobDiscovery(job_id=job_id, source="new_notice"))
    actions.return_to("jobs")
```

### 会话与消息

```python
conversations = actions.read_conversation_list()   # B3

for conv_item in conversations.items:
    conv = HRConversation(
        conversation_key=make_conv_key(conv_item),
        platform="boss",
        contact_name=conv_item.contact_name,
        company=conv_item.company,
        job_id=conv_item.job_id,
    )
    insert_conversation(conn, conv)

    chat = actions.read_conversation()
    for msg in chat.messages:
        insert_message(conn, HRMessage(
            conversation_key=conv.conversation_key,
            direction=msg.direction,
            message_type=msg.message_type,
            content=msg.content,
        ))
```

### 工作流追踪

```python
op = OperationRecord(
    operation_id="op_new_batch_001",
    platform="boss",
    workflow_id="new_job_batch_v1",
    worker_id="codex_1",
)
insert_operation(conn, op)

decision = WorkflowDecision(
    operation_id="op_new_batch_001",
    decision_type="send_message",
    subject_type="job",
    subject_key="job_123",
    decision_value="Hi，我对这个职位感兴趣",
    authorized=False,
)
insert_decision(conn, decision)

# 授权后
decision.authorized = True
decision.action_taken = True
decision.action_result = "success"
update_model(conn, decision)

insert_trace(conn, TraceRecord(
    trace_id="trace_001",
    operation_id="op_new_batch_001",
    action_name="send_message",
    status="success",
))
```

## 约定

- 业务代码优先通过查询接口操作，不直接写 SQL。
- 决策与执行分离：先创建 `WorkflowDecision(authorized=False)`，授权后再执行并更新结果。
- 关键操作同时写 `OperationRecord` 和 `TraceRecord`。
