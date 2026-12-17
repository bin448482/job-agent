# job-agent 数据库 ER 图

> 当前关系以 `database/schema.sql` 为准：7 张表、1 个视图。旧版 `trace_records`、`page_snapshots` 与 `vw_pending_conversations` 已不属于当前 schema。

## 实体关系

```mermaid
erDiagram
    JOBS ||--o{ JOB_LISTING_ALIASES : aliases
    JOBS ||--o{ JOB_DISCOVERIES : discoveries
    JOBS o{--o| HR_CONVERSATIONS : related_job
    HR_CONVERSATIONS ||--o{ HR_MESSAGES : messages
    OPERATION_RECORDS ||--o{ WORKFLOW_DECISIONS : decisions
```

`workflow_decisions.subject_type` 与 `subject_key` 表示动态业务主体，不是数据库外键；主体类型为 `conversation`、`job`、`message`、`capture` 或 `operation`。检查点数据存于独立 LangGraph 检查点库，不在以下七表中。

## 实体与约束

| 表 | 主键 | 关系及要点 |
|---|---|---|
| `jobs` | `id` | `dedupe_key` 唯一；职位主记录，不含 `platform_job_id`、`detail_complete`、`source_item`。 |
| `job_listing_aliases` | `alias_key` | `job_id → jobs.id`，删除职位时级联删除；将列表显示别名关联到规范职位。 |
| `job_discoveries` | `id` | `job_id → jobs.id`，删除职位时级联删除；记录发现来源、时间及可选 `operation_id`。 |
| `hr_conversations` | `conversation_key` | 可选 `job_id → jobs.id`，删除职位时置空；有公司会话由部分唯一索引约束身份，无公司会话键按联系人及职位/预览摘要派生。 |
| `hr_messages` | `id` | `message_key` 唯一；`conversation_key → hr_conversations.conversation_key`，删除会话时级联删除。消息顺序使用 `observed_at` 与行 id，不含 `message_index`。 |
| `operation_records` | `operation_id` | 一次工作流运行的持久记录；运行明细列为 `run_detail`。 |
| `workflow_decisions` | `id` | `operation_id → operation_records.operation_id`，删除 operation 时级联删除；记录决策、授权来源和动作结果。 |

```mermaid
flowchart LR
    jobs -->|1:N| job_listing_aliases
    jobs -->|1:N| job_discoveries
    jobs -.->|可选 job_id| hr_conversations
    hr_conversations -->|1:N| hr_messages
    operation_records -->|1:N| workflow_decisions
    workflow_decisions -.->|subject_type + subject_key，动态引用| jobs
    workflow_decisions -.->|subject_type + subject_key，动态引用| hr_conversations
    workflow_decisions -.->|subject_type + subject_key，动态引用| hr_messages
```

## 索引与视图

- 职位：`idx_jobs_platform`、`idx_jobs_company`、`idx_jobs_first_seen`、`idx_job_listing_aliases_job_id`、`idx_job_discoveries_job_id`、`idx_job_discoveries_discovered_at`。
- 会话与消息：`idx_hr_conversations_platform`、`idx_hr_conversations_job_id`、`idx_hr_conversations_updated_at`、`ux_hr_conversations_identity`、`idx_hr_messages_conversation_key`、`idx_hr_messages_conversation_observed`、`idx_hr_messages_observed_at`、`idx_hr_messages_direction`。
- 操作与决策：`idx_operation_records_started_at`、`idx_workflow_decisions_operation_id`、`idx_workflow_decisions_subject`、`idx_workflow_decisions_decision_type`、`idx_workflow_decisions_type_subject`、`idx_workflow_decisions_type_result`。
- 唯一视图 `vw_operation_summary` 汇总 operation 的决定数、已执行动作数与 `run_detail`；`trace_entries` 固定为 0，因为 trace 以设备侧 JSONL 文件记录，不存于业务 schema 表中。

Inbox 查询通过 `database.queries` 从现有会话、消息和决定记录推导列表/详情及待办状态，不使用独立 pending 视图。查询接口与迁移状态见 [Schema 设计说明](数据库_Schema_设计说明.md)、[数据库审核复盘](数据库_表结构与数据审核_复盘.md) 和 [剩余结构问题修复方案](数据库_剩余结构问题_修复方案.md)。
