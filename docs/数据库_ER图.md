# job-agent 数据库 ER 图

## 整体关系图

```
┌─────────────────────────────────────────────────────────────────────┐
│                        job-agent 数据库关系                          │
└─────────────────────────────────────────────────────────────────────┘

                              ┌──────────────┐
                              │   jobs       │
                              │  (职位主表)  │
                              └──────────────┘
                                    ▲
                    ┌───────────────┼───────────────┐
                    │               │               │
                    │ (1:N)         │ (1:N)         │ (1:N)
                    │               │               │
         ┌──────────────────┐  ┌──────────────┐  ┌────────────────────┐
         │job_listing_      │  │job_          │  │hr_conversations    │
         │aliases           │  │discoveries   │  │(聊天会话主表)      │
         │(别名映射)        │  │(发现记录)    │  └────────────────────┘
         └──────────────────┘  └──────────────┘           ▲
                                                           │
                                                  (1:N)    │
                                                           │
                                                  ┌────────────────────┐
                                                  │hr_messages         │
                                                  │(消息记录)          │
                                                  └────────────────────┘


┌─────────────────────────────────────────────────────────────────────┐
│                        决策与操作追踪                                 │
└─────────────────────────────────────────────────────────────────────┘

                      ┌────────────────────────┐
                      │operation_records       │
                      │(本轮操作入口)          │
                      │operation_id (PK)      │
                      └────────────────────────┘
                                ▲
                    ┌───────────┴────────────┬──────────────┐
                    │ (1:N)                  │ (1:N)        │ (1:N)
                    │                        │              │
         ┌──────────────────────┐  ┌─────────────────────┐  ┌─────────────────┐
         │workflow_decisions    │  │trace_records        │  │page_snapshots   │
         │(工作流决策)          │  │(详细trace/ADB)      │  │(页面快照)       │
         │decision_type         │  │(device_call_type)   │  │(可选备份)       │
         │subject_key ───────┐  │  └─────────────────────┘  └─────────────────┘
         └────────┬──────────┼──┘
                  │          │
         ┌────────┴──┐  ┌────┴──────┐
         │指向三种   │  │目标类型   │
         │对象之一   │  │(C/J/M)    │
         │           │  │           │
      ┌──┴───┐  ┌────┴──┴────┐  ┌──┴──────┐
      │ job  │  │conversation│  │ message  │
      │  id  │  │   _key      │  │   _key   │
      └──────┘  └─────────────┘  └──────────┘
```

---

## 详细关系说明

### 一、职位域（Jobs Domain）

```
jobs (职位主表)
├── id: PK
├── dedupe_key: UNIQUE (防重)
├── platform: 'boss' / 'liepin'
└── ...职位信息字段...
    ▼
job_listing_aliases (1:N)
├── alias_key: PK
├── job_id: FK → jobs.id
└── 列表页别名映射

jobs (1:N)
└── job_discoveries
    ├── id: PK
    ├── job_id: FK → jobs.id
    └── 职位发现历史
```

**关键点**：
- `jobs.id` 是本库唯一身份
- `dedupe_key` 防止跨运行重复
- `job_listing_aliases` 处理同一职位的多个别名
- `job_discoveries` 追踪职位来源（new_notice/recommended 等）

---

### 二、HR 会话域（HR Domain）

```
hr_conversations (聊天会话主表)
├── conversation_key: PK (稳定标识)
├── platform: 'boss' / 'liepin'
├── contact_name: HR 名称
├── job_id: FK → jobs.id (可选)
└── ...会话信息...
    ▼
hr_messages (1:N)
├── message_key: PK (稳定标识)
├── conversation_key: FK → hr_conversations.conversation_key
├── direction: 'inbound' / 'outbound' / 'system'
├── message_type: 'text' / 'card' / 'image' / 'voice'
└── ...消息内容...
```

**关键点**：
- `conversation_key` 是稳定标识，不依赖行号
- `job_id` 是可选 FK（同一 HR 可能多个职位）
- `message_key` 是消息的全局唯一标识
- 消息顺序由 `message_index` + `observed_at` 确定

---

### 三、决策与操作追踪（Decision & Operation Domain）

```
operation_records (本轮操作入口)
├── operation_id: PK (UUID)
├── workflow_id: 工作流标识
├── started_at / ended_at
└── final_status: 'completed' / 'paused' / 'error'
    ▼
    ├─→ workflow_decisions (1:N)
    │   ├── id: PK
    │   ├── operation_id: FK → operation_records.operation_id
    │   ├── decision_type: 'send_reply' / 'delete_conversation'
    │   ├── subject_type: 'conversation' / 'job' / 'message'
    │   ├── subject_key: 指向目标的稳定标识
    │   ├── authorized: 是否已授权
    │   ├── action_taken: 是否已执行
    │   └── action_result: 执行结果（JSON）
    │
    ├─→ trace_records (1:N)
    │   ├── trace_id: 本次运行的 trace ID
    │   ├── operation_id: FK → operation_records.operation_id
    │   ├── action_name: 'inspect_page' / 'send_text'
    │   ├── device_call_type: 'adb' / 'uiautomator'
    │   ├── device_call_command
    │   ├── status: 'success' / 'error' / 'timeout'
    │   └── result_data / error_msg
    │
    └─→ page_snapshots (1:N)
        ├── trace_id
        ├── operation_id: FK → operation_records.operation_id
        ├── page_kind: 页面分类
        ├── page_state_json
        └── screenshot_path
```

**关键点**：
- `operation_id` 是每次运行的唯一标识
- `workflow_decisions` 是**核心创新**，记录外部决策
- `workflow_decisions.subject_key` 是动态 FK，指向 job_id / conversation_key / message_key
- `trace_records` 和 `page_snapshots` 属于诊断数据，非必需

---

## 完整 ER 图（Mermaid）

```mermaid
erDiagram
    JOBS ||--o{ JOB_LISTING_ALIASES : has
    JOBS ||--o{ JOB_DISCOVERIES : has
    JOBS ||--o{ HR_CONVERSATIONS : related_to
    HR_CONVERSATIONS ||--o{ HR_MESSAGES : contains
    
    OPERATION_RECORDS ||--o{ WORKFLOW_DECISIONS : has
    OPERATION_RECORDS ||--o{ TRACE_RECORDS : has
    OPERATION_RECORDS ||--o{ PAGE_SNAPSHOTS : has
    
    WORKFLOW_DECISIONS ||--o{ JOBS : targets
    WORKFLOW_DECISIONS ||--o{ HR_CONVERSATIONS : targets
    WORKFLOW_DECISIONS ||--o{ HR_MESSAGES : targets

    JOBS {
        int id PK
        string dedupe_key UK
        string platform
        string platform_job_id
        string title
        string salary
        string company
        string location
        string recruiter
        text detail_text
        boolean detail_complete
        string source_item
        timestamp first_seen_at
        timestamp last_seen_at
    }

    JOB_LISTING_ALIASES {
        string alias_key PK
        string listing_title
        string listing_company
        string platform
        int job_id FK
    }

    JOB_DISCOVERIES {
        int id PK
        int job_id FK
        string operation_id
        timestamp discovered_at
        string source
    }

    HR_CONVERSATIONS {
        string conversation_key PK
        string platform
        string contact_name
        string company
        string position
        int job_id FK
        string last_intent
        text last_inbound_text
        text last_outgoing_text
        timestamp last_outgoing_at
        text pending_outgoing_text
        timestamp created_at
        timestamp updated_at
    }

    HR_MESSAGES {
        int id PK
        string message_key UK
        string conversation_key FK
        string platform
        string direction
        string message_type
        text content
        string classification
        string reason_code
        timestamp observed_at
        int message_index
    }

    OPERATION_RECORDS {
        string operation_id PK
        string platform
        string workflow_id
        string worker_id
        timestamp started_at
        timestamp ended_at
        int action_count
        int decisions_count
        string final_status
        text final_reason
    }

    WORKFLOW_DECISIONS {
        int id PK
        string operation_id FK
        string workflow_id
        string decision_type
        string subject_type
        string subject_key
        text decision_value
        boolean authorized
        text authorization_note
        boolean action_taken
        text action_result
        timestamp action_at
        timestamp created_at
    }

    TRACE_RECORDS {
        int id PK
        string trace_id
        string operation_id FK
        string action_name
        string device_call_type
        text device_call_command
        text device_response
        string status
        string error_code
        text error_msg
        text result_data
        string page_kind
        text page_snapshot
        timestamp executed_at
        int duration_ms
    }

    PAGE_SNAPSHOTS {
        int id PK
        string trace_id
        string operation_id FK
        string platform
        string page_kind
        text page_state_json
        string screenshot_path
        timestamp captured_at
    }
```

---

## 关键外键关系总结

| 源表 | 源字段 | 目标表 | 目标字段 | 基数 | 说明 |
|---|---|---|---|---|---|
| `job_listing_aliases` | `job_id` | `jobs` | `id` | N:1 | 多个别名→一个职位 |
| `job_discoveries` | `job_id` | `jobs` | `id` | N:1 | 多次发现→一个职位 |
| `hr_conversations` | `job_id` | `jobs` | `id` | N:1 | 多个会话→一个职位（可选） |
| `hr_messages` | `conversation_key` | `hr_conversations` | `conversation_key` | N:1 | 多条消息→一个会话 |
| `workflow_decisions` | `operation_id` | `operation_records` | `operation_id` | N:1 | 多个决策→一个操作 |
| `trace_records` | `operation_id` | `operation_records` | `operation_id` | N:1 | 多条trace→一个操作 |
| `page_snapshots` | `operation_id` | `operation_records` | `operation_id` | N:1 | 多个快照→一个操作 |
| `workflow_decisions` | `subject_key` | jobs / hr_conversations / hr_messages | id / conversation_key / message_key | N:1 | **动态 FK**（由 subject_type 决定） |

---

## 动态 FK 说明（Workflow Decisions）

`workflow_decisions` 中的 `subject_key` 不是传统 FK，而是根据 `subject_type` 动态指向不同表：

```
IF subject_type = 'job'
    THEN subject_key → jobs.id
ELSE IF subject_type = 'conversation'
    THEN subject_key → hr_conversations.conversation_key
ELSE IF subject_type = 'message'
    THEN subject_key → hr_messages.message_key
```

**原因**：一个决策可以作用于多种对象类型，使用动态 FK 避免多表冗余。

**查询示例**：
```sql
-- 查找所有关于某个职位的决策
SELECT * FROM workflow_decisions
WHERE subject_type = 'job' AND subject_key = '123';

-- 查找所有关于某个会话的决策
SELECT * FROM workflow_decisions
WHERE subject_type = 'conversation' AND subject_key = 'boss#hr1#job456';

-- 查找所有待执行的决策
SELECT * FROM workflow_decisions
WHERE action_taken = 0 AND authorized = 1
ORDER BY created_at ASC;
```

---

## 数据流示意

```
用户/工作流启动
        ▼
operation_records 创建 (operation_id)
        ▼
        ├─ job 页面 ──→ read_job_detail() 
        │               ▼
        │        trace_records (ADB调用)
        │        page_snapshots (页面快照)
        │               ▼
        │        jobs (职位信息更新)
        │        job_discoveries (记录发现)
        │
        ├─ HR 会话 ──→ open_conversation()
        │               ▼
        │        trace_records (导航调用)
        │               ▼
        │        hr_conversations (会话状态)
        │        hr_messages (消息读取)
        │
        └─ 用户决策 ──→ send_reply() 或 delete_conversation()
                        ▼
                 workflow_decisions (记录决策)
                        ▼
                 authorized=True ──→ action_taken=True
                        ▼
                 trace_records (执行动作)
                 (若成功) hr_messages (新增消息)
                        ▼
                 operation_records (终态更新)
```

---

## 视图与查询路由

### 路由 1：查看某次操作的完整过程

```sql
-- 获取操作摘要
SELECT * FROM vw_operation_summary
WHERE operation_id = 'op-20261205-worker1-abc123';

-- 获取本次所有决策
SELECT * FROM workflow_decisions
WHERE operation_id = 'op-20261205-worker1-abc123'
ORDER BY created_at;

-- 获取本次所有 trace
SELECT * FROM trace_records
WHERE operation_id = 'op-20261205-worker1-abc123'
ORDER BY executed_at;
```

### 路由 2：查看待处理的会话

```sql
SELECT * FROM vw_pending_conversations
ORDER BY updated_at DESC;
```

### 路由 3：查看某个 HR 的沟通历史

```sql
SELECT
    c.conversation_key,
    c.contact_name,
    COUNT(m.id) as msg_count,
    MAX(m.observed_at) as last_msg_at,
    c.pending_outgoing_text
FROM hr_conversations c
LEFT JOIN hr_messages m ON c.conversation_key = m.conversation_key
WHERE c.contact_name = '张三'
GROUP BY c.conversation_key;

-- 查看具体消息
SELECT * FROM hr_messages
WHERE conversation_key = 'boss#hr123#job456'
ORDER BY message_index;
```

### 路由 4：查看某个职位的所有相关对象

```sql
-- 职位本身
SELECT * FROM jobs WHERE id = 123;

-- 职位的所有别名
SELECT * FROM job_listing_aliases WHERE job_id = 123;

-- 职位的发现历史
SELECT * FROM job_discoveries WHERE job_id = 123 ORDER BY discovered_at;

-- 与该职位相关的所有会话
SELECT * FROM hr_conversations WHERE job_id = 123;

-- 与该职位的所有决策
SELECT * FROM workflow_decisions
WHERE subject_type = 'job' AND subject_key = '123';
```

---

## 下一步建议

1. **验证 PK 策略**：
   - `conversation_key` 和 `message_key` 的生成规则
   - 确保跨平台（BOSS/猎聘）唯一性

2. **性能索引**：
   - 添加复合索引（如 `(operation_id, created_at)`）
   - 若查询很多，考虑分区（按 operation_id）

3. **数据导入**：
   - 设计从旧项目迁移的脚本
   - 验证数据一致性

4. **权限管理**：
   - 若多用户，考虑添加 `created_by` / `authorized_by` 字段
