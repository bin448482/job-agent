# job-agent 数据库 ER 图

本文用一张图说明当前 SQLite 业务库的表关系。字段、索引和初始化/迁移命令以[数据库 Schema 设计说明](数据库_Schema_设计说明.md)及 [`database/schema.sql`](../database/schema.sql) 为准。

## 实体关系

```mermaid
erDiagram
    JOBS ||--o{ JOB_LISTING_ALIASES : "列表别名"
    JOBS ||--o{ JOB_DISCOVERIES : "发现记录"
    JOBS o|--o{ HR_CONVERSATIONS : "关联职位"
    HR_CONVERSATIONS ||--o{ HR_MESSAGES : "会话消息"
    OPERATION_RECORDS ||--o{ WORKFLOW_DECISIONS : "运行决定"
```

`workflow_decisions.subject_type` 与 `subject_key` 是应用层动态主体引用，不是 SQLite 外键；可引用 `conversation`、`job`、`message`、`capture` 或 `operation`。LangGraph 检查点使用独立 SQLite 文件，不属于业务库七表。

## 表和约束

| 表 | 主键 | 用途与主要关系 |
|---|---|---|
| `jobs` | `id` | 职位规范记录；`dedupe_key` 唯一。 |
| `job_listing_aliases` | `alias_key` | 列表展示别名，`job_id → jobs.id`，删除职位时级联。 |
| `job_discoveries` | `id` | 职位发现事件，`job_id → jobs.id`。 |
| `hr_conversations` | `conversation_key` | HR 会话；可选 `job_id → jobs.id`，删除职位时置空；有公司身份由部分唯一索引约束。 |
| `hr_messages` | `id` | 会话消息；`message_key` 唯一，`conversation_key → hr_conversations.conversation_key`，删除会话时级联。 |
| `operation_records` | `operation_id` | 一次工作流运行的状态、计数和明细。 |
| `workflow_decisions` | `id` | 运行中的决定、授权来源和动作结果；`operation_id → operation_records.operation_id`，删除运行时级联。 |

`hr_messages` 不保存 `message_index`；消息顺序由 `observed_at` 与行 id 共同确定。Inbox 清单、详情和待办状态由查询层从现有会话、消息和决定记录投影，不使用独立 pending 视图。

## 视图与边界

当前唯一视图为 `vw_operation_summary`，汇总运行的决定数、已执行动作数和 `run_detail`。设备调用 trace 写入本机 JSONL，不写入业务表。历史文档中出现的 `trace_records`、`page_snapshots` 和 `vw_pending_conversations` 不属于当前 schema。

```mermaid
flowchart LR
    DB["业务 SQLite：七张表与一个视图"]
    CP["独立 LangGraph 检查点 SQLite"]
    TRACE["本机设备调用 trace：JSONL"]
    LOCAL["忽略的本机数据：语料、catalog 等"]
```

图中各节点是分开的存储边界；检查点、trace 与本机语料都不属于业务库，也不与业务表建立数据库关系。

数据库关系图不代表真实业务库已经迁移，也不代表任何设备工作流已经通过确定性验收或真机观察覆盖。
