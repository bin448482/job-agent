---
id: job-agent-quick-reference
name: Job-Agent 快速参考
description: job-agent 项目的 BOSS action 操作指南与数据库模型查询。快速了解 B0-B3 业务动作、数据模型、工作流决策和数据库查询接口。
tags:
  - job-agent
  - BOSS
  - database
  - actions
  - workflow
supports:
  - claude
  - codex
---

# Job-Agent 快速参考

快速查询 job-agent 项目的 BOSS 业务动作（B0-B3）、数据库模型和工作流接口。

## 一、BOSS 业务动作快速查询

### B0 页面导航（Navigation）

**入口方法：** `BossActions(device).inspect_page()` 等

| 方法 | 功能 | 返回 | 说明 |
|-----|------|------|------|
| `inspect_page(*, timeout_s)` | 识别当前页面 | `PageState` | 返回页面种类、包名、Activity、标记 |
| `enter_app(*, timeout_s)` | 进入 BOSS APP | - | 启动 `com.hpbr.bosszhipin` |
| `open_jobs(source, *, timeout_s)` | 打开职位列表 | `ListPage[Job]` | source: `recommended`/`new_notice`/`new_tab`；仅 `recommended` 实现 |
| `open_messages(*, timeout_s)` | 打开消息列表 | `ListPage[Conversation]` | 切到消息页 |
| `return_to(target, *, timeout_s)` | 返回指定页面 | - | target: `jobs`/`messages` |

**页面类型（PageKind）：**
- `HOME` / `JOBS` / `JOB_DETAIL` / `MESSAGES` / `CHAT` / `DIALOG` / `LOGIN` / `UNKNOWN`

**已知限制：**
- 底部导航点击偶发被页面过渡吞掉，会重试一次
- 仅支持 `recommended` 职位来源；`new_notice` / `new_tab` 未实现

---

### B1 职位读取（Jobs）

**入口方法：** `BossActions(device).read_job_list()` 等

| 方法 | 功能 | 返回 | 说明 |
|-----|------|------|------|
| `read_job_list(*, timeout_s)` | 读取职位列表（当前视口） | `ListPage[JobCard]` | 不声称全量；返回当前可见职位 |
| `scroll_jobs(direction, *, timeout_s)` | 滚动职位列表 | `ListPage[JobCard]` | direction: `up`/`down`；`down` 表示浏览后续内容 |
| `open_job(ref, *, timeout_s)` | 打开职位详情 | - | ref 是 JobCard 引用 |
| `read_job_detail(*, timeout_s)` | 读取职位详情 | `JobDetail` | 返回当前详情视口；不声称完整 JD |

**数据模型：**
```python
@dataclass
class JobCard:
    """职位卡片（列表项）"""
    platform_job_id: str           # 平台职位 ID
    title: str                     # 职位标题（已规范化，去掉徽标）
    salary: str                    # 薪资范围
    company: str                   # 公司名（列表简称）
    location: str                  # 工作地点
    recruiter: str                 # 招聘者名字

@dataclass
class JobDetail:
    """职位详情"""
    # 包含上述 JobCard 的所有字段，加上
    detail_text: str               # JD 详情文本
    detail_complete: bool          # 是否翻页收集了完整 JD
```

**已知限制：**
- 只返回当前视口内容，不自动翻页获取完整 JD
- 列表公司简称与详情全称互含时不算冲突
- 职位卡片标题已规范化（去掉 `&@` 徽标）

---

### B3 会话读取（Messages）

**入口方法：** `BossActions(device).read_conversation_list()` 等

| 方法 | 功能 | 返回 | 说明 |
|-----|------|------|------|
| `set_conversation_filter(mode, *, timeout_s)` | 设置会话筛选 | - | mode: `all`/`unread`/`read` 或实际标签 |
| `read_conversation_list(*, timeout_s)` | 读取会话列表（当前视口） | `ListPage[ConversationItem]` | 返回当前可见会话 |
| `scroll_conversations(direction, *, timeout_s)` | 滚动会话列表 | `ListPage[ConversationItem]` | direction: `up`/`down` |
| `open_conversation(ref, *, timeout_s)` | 打开会话聊天窗 | - | ref 是 ConversationItem 引用 |
| `read_conversation(*, timeout_s)` | 读取当前聊天视口 | `ChatPage` | 返回聊天历史、身份信息 |
| `scroll_conversation(direction, *, timeout_s)` | 滚动聊天历史 | `ChatPage` | direction: `up`/`down` |

**数据模型：**
```python
@dataclass
class ConversationItem:
    """会话列表项"""
    conversation_key: str          # 会话唯一键
    contact_name: str              # 联系人名字
    company: str                   # 公司名
    position: str                  # 职位名（如有）
    recruiter_id: str              # 招聘者 ID
    last_message: str              # 最后一条消息预览
    unread: bool                   # 是否未读

@dataclass
class ChatPage:
    """聊天视口"""
    conversation_key: str          # 会话 ID
    messages: list[ChatMessage]    # 聊天消息列表
    contact_identity: dict         # 联系人身份（name, company, position）
```

**已知限制：**
- 会话筛选面板未展开时看不到「未读/已读」标记
- 聊天身份核对优先使用会话 ID；无 ID 时用联系人名 + 公司
- 仅读取当前视口，不自动翻页
- **B2 发送消息、B4 清理未实现**

---

## 二、数据库表完整清单

### 表结构（9 个核心表）

| 表名 | 主键 | 用途 | 关键字段 |
|-----|------|------|--------|
| `jobs` | `id` | 去重后的职位列表 | dedupe_key, platform, platform_job_id, detail_complete |
| `job_listing_aliases` | `alias_key` | 职位别名映射 | job_id, listing_title, listing_company |
| `job_discoveries` | `id` | 职位发现记录 | job_id, operation_id, discovered_at, source |
| `hr_conversations` | `conversation_key` | 会话主表 | platform, contact_name, job_id, pending_outgoing_text |
| `hr_messages` | `id` | 聊天消息 | conversation_key, direction, message_type, classification |
| `operation_records` | `operation_id` | 工作流操作记录 | workflow_id, worker_id, final_status, action_count |
| `workflow_decisions` | `id` | 工作流决策 | operation_id, decision_type, subject_key, authorized, action_taken |
| `trace_records` | `id` | 设备/UI 操作追踪 | operation_id, action_name, device_call_type, status |
| `page_snapshots` | `id` | 页面截图与状态 | operation_id, page_kind, screenshot_path, captured_at |

### 表详细说明

#### 1. jobs（职位主表）
```sql
CREATE TABLE jobs (
    id INTEGER PRIMARY KEY,
    dedupe_key TEXT UNIQUE,              -- 去重键（平台+职位ID+公司）
    platform TEXT CHECK (platform IN ('boss', 'liepin')),
    platform_job_id TEXT,
    title TEXT,                           -- 职位标题
    salary TEXT,                          -- 薪资范围
    company TEXT,                         -- 公司名
    location TEXT,                        -- 工作地点
    recruiter TEXT,                       -- 招聘者
    detail_text TEXT,                     -- JD 详情
    detail_complete INTEGER DEFAULT 0,    -- 是否完整 JD
    source_item TEXT,                     -- 来源（recommended/new_notice）
    first_seen_at TEXT,                   -- 首次发现
    last_seen_at TEXT,                    -- 最后发现
    last_opened_at TEXT,                  -- 最后打开
    continue_clicked_at TEXT,             -- 最后点击继续沟通
    communication_note TEXT,              -- 沟通备注
    created_at TEXT,
    updated_at TEXT
);
```
**索引**：platform, company, first_seen_at

#### 2. job_listing_aliases（职位别名）
```sql
CREATE TABLE job_listing_aliases (
    alias_key TEXT PRIMARY KEY,           -- 别名键（平台+标题+公司）
    listing_title TEXT,                   -- 列表显示标题
    listing_company TEXT,                 -- 列表显示公司
    platform TEXT,
    job_id INTEGER REFERENCES jobs(id),   -- 对应职位 ID
    created_at TEXT,
    updated_at TEXT
);
```
**用途**：处理同一职位在不同时间的标题/公司名差异

#### 3. job_discoveries（职位发现记录）
```sql
CREATE TABLE job_discoveries (
    id INTEGER PRIMARY KEY,
    job_id INTEGER REFERENCES jobs(id),   -- 职位 ID
    operation_id TEXT,                    -- 发现来自哪个操作
    discovered_at TEXT,                   -- 发现时间
    source TEXT,                          -- 来源标识
    created_at TEXT
);
```
**索引**：job_id, discovered_at

#### 4. hr_conversations（会话主表）
```sql
CREATE TABLE hr_conversations (
    conversation_key TEXT PRIMARY KEY,    -- 会话键（平台+联系人+公司+职位ID）
    platform TEXT,
    contact_name TEXT,                    -- 联系人名
    company TEXT,                         -- 公司名
    position TEXT,                        -- 职位名
    recruiter_id TEXT,                    -- 招聘者 ID
    job_id INTEGER REFERENCES jobs(id),   -- 关联职位
    last_intent TEXT,                     -- 最后交互意图
    last_inbound_text TEXT,               -- 最后入站消息
    last_outgoing_text TEXT,              -- 最后出站消息
    last_outgoing_at TEXT,                -- 最后出站时间
    pending_outgoing_text TEXT,           -- 待发送消息草稿
    pending_outgoing_at TEXT,             -- 草稿创建时间
    created_at TEXT,
    updated_at TEXT,
    last_read_at TEXT,                    -- 最后读取时间
    UNIQUE (platform, contact_name, job_id)
);
```
**索引**：platform, job_id, updated_at

#### 5. hr_messages（消息记录）
```sql
CREATE TABLE hr_messages (
    id INTEGER PRIMARY KEY,
    message_key TEXT UNIQUE,              -- 消息键（消息唯一标识）
    conversation_key TEXT REFERENCES hr_conversations,
    platform TEXT,
    direction TEXT CHECK (direction IN ('inbound', 'outbound', 'system', 'unknown')),
    message_type TEXT CHECK (message_type IN ('text', 'card', 'image', 'voice', 'unknown')),
    content TEXT,                         -- 消息内容
    classification TEXT,                  -- 分类（greeting/follow_up）
    reason_code TEXT,                     -- 原因码
    observed_at TEXT,                     -- 观察时间
    message_index INTEGER,                -- 在会话中的序号
    created_at TEXT,
    updated_at TEXT
);
```
**索引**：conversation_key, observed_at, direction

#### 6. operation_records（操作记录）
```sql
CREATE TABLE operation_records (
    operation_id TEXT PRIMARY KEY,        -- UUID
    platform TEXT,
    workflow_id TEXT,                     -- 工作流 ID
    worker_id TEXT,                       -- 执行者 ID
    started_at TEXT,                      -- 开始时间
    ended_at TEXT,                        -- 结束时间
    action_count INTEGER DEFAULT 0,       -- 执行动作数
    decisions_count INTEGER DEFAULT 0,    -- 做出决策数
    final_status TEXT,                    -- success/failed/partial
    final_reason TEXT,                    -- 失败原因
    error_detail TEXT,                    -- 错误详情
    created_at TEXT
);
```
**索引**：started_at

#### 7. workflow_decisions（工作流决策）
```sql
CREATE TABLE workflow_decisions (
    id INTEGER PRIMARY KEY,
    operation_id TEXT REFERENCES operation_records,
    workflow_id TEXT,                     -- 工作流 ID
    decision_type TEXT,                   -- send_message/skip/etc
    subject_type TEXT CHECK (subject_type IN ('conversation', 'job', 'message')),
    subject_key TEXT,                     -- 主体 ID
    decision_value TEXT,                  -- 决策值（如消息内容）
    authorized INTEGER DEFAULT 0,         -- 是否授权（0/1）
    authorization_note TEXT,              -- 授权备注
    action_taken INTEGER DEFAULT 0,       -- 是否执行（0/1）
    action_result TEXT,                   -- success/failed/etc
    action_at TEXT,                       -- 执行时间
    created_at TEXT,
    updated_at TEXT
);
```
**索引**：operation_id, (subject_type, subject_key), decision_type

#### 8. trace_records（追踪记录）
```sql
CREATE TABLE trace_records (
    id INTEGER PRIMARY KEY,
    trace_id TEXT,                        -- 追踪 ID
    operation_id TEXT REFERENCES operation_records,
    action_name TEXT,                     -- 动作名（tap_button/swipe）
    device_call_type TEXT,                -- adb_shell/screenshot/etc
    device_call_command TEXT,             -- 命令行
    device_response TEXT,                 -- 响应摘要
    status TEXT CHECK (status IN ('success', 'error', 'timeout', 'unknown')),
    error_code TEXT,                      -- 错误代码
    error_msg TEXT,                       -- 错误消息
    result_data TEXT,                     -- 结果数据
    page_kind TEXT,                       -- 页面类型
    page_snapshot TEXT,                   -- 页面快照
    executed_at TEXT,                     -- 执行时间
    duration_ms INTEGER,                  -- 耗时（毫秒）
    created_at TEXT
);
```
**索引**：trace_id, operation_id, action_name, executed_at

#### 9. page_snapshots（页面快照）
```sql
CREATE TABLE page_snapshots (
    id INTEGER PRIMARY KEY,
    trace_id TEXT,                        -- 对应追踪 ID
    operation_id TEXT REFERENCES operation_records,
    platform TEXT,
    page_kind TEXT,                       -- 页面类型
    page_state_json TEXT,                 -- 页面状态 JSON
    screenshot_path TEXT,                 -- 截图路径
    captured_at TEXT,                     -- 捕获时间
    created_at TEXT
);
```
**索引**：trace_id, operation_id, platform

### 视图（2 个）

#### vw_pending_conversations（待处理会话）
```sql
-- 返回有未读消息或待发送草稿的会话
SELECT
    conversation_key,
    platform,
    contact_name,
    company,
    position,
    unread_inbound_count,          -- 未读入站消息数
    pending_outgoing_text,         -- 待发送文本
    last_read_at,
    updated_at
FROM vw_pending_conversations
WHERE platform = 'boss'
ORDER BY updated_at DESC;
```

**用途**：快速找到需要处理的会话

#### vw_operation_summary（操作汇总）
```sql
-- 返回操作的汇总统计
SELECT
    operation_id,
    workflow_id,
    started_at,
    ended_at,
    decisions_made,                -- 决策总数
    actions_executed,              -- 执行的动作数
    trace_entries,                 -- 追踪条目数
    final_status,
    error_detail
FROM vw_operation_summary
WHERE workflow_id = 'new_job_batch_v1';
```

**用途**：快速查看工作流执行统计

---

## 三、数据库查询接口完整参考

### 导入

```python
from database.queries import (
    open_db, transaction, db_transaction,
    insert_model, update_model, delete_model,
    insert_job, insert_conversation, insert_message,
    insert_operation, insert_decision, insert_trace, insert_snapshot,
    list_jobs, get_pending_conversations, get_operation_summary
)
from database import Job, HRConversation, HRMessage, WorkflowDecision, OperationRecord, TraceRecord, PageSnapshot
```

### 连接与事务

#### 打开数据库
```python
# 内存数据库（测试用）
conn = open_db(":memory:", initialize=True)

# 文件数据库
conn = open_db("data/job_agent.sqlite3", initialize=True, timeout=5.0)
```

#### 事务管理
```python
from database.queries import transaction

# 自动提交/回滚
with transaction(conn):
    insert_job(conn, job)
    insert_decision(conn, decision)
    # 若异常则自动回滚，否则提交
```

### 插入操作

#### 通用插入（任何模型）
```python
def insert_model(conn, model: ModelMixin) -> Any:
    """插入模型，返回主键值"""
    # 自动处理 NULL 值、布尔值转换
```

#### 职位插入
```python
def insert_job(conn, job: Job) -> int:
    """插入职位，返回生成的 ID"""
    return insert_model(conn, job)

# 使用例
job = Job(
    platform="boss",
    platform_job_id="12345",
    title="Python 工程师",
    company="字节跳动",
    salary="25K-35K",
    dedupe_key="boss_12345_bytedance"
)
job_id = insert_job(conn, job)
```

#### 会话插入
```python
def insert_conversation(conn, conversation: HRConversation) -> str:
    """插入会话，返回 conversation_key"""
    return insert_model(conn, conversation)
```

#### 消息插入
```python
def insert_message(conn, message: HRMessage) -> int:
    """插入消息，返回生成的 ID"""
    return insert_model(conn, message)
```

#### 操作记录插入
```python
def insert_operation(conn, operation: OperationRecord) -> str:
    """插入操作记录，返回 operation_id"""
    return insert_model(conn, operation)
```

#### 工作流决策插入
```python
def insert_decision(conn, decision: WorkflowDecision) -> int:
    """插入决策，返回生成的 ID"""
    return insert_model(conn, decision)
```

#### 追踪记录插入
```python
def insert_trace(conn, trace: TraceRecord) -> int:
    """插入追踪记录，返回生成的 ID"""
    return insert_model(conn, trace)
```

#### 页面快照插入
```python
def insert_snapshot(conn, snapshot: PageSnapshot) -> int:
    """插入页面快照，返回生成的 ID"""
    return insert_model(conn, snapshot)
```

### 更新操作

#### 通用更新
```python
def update_model(conn, model: ModelMixin) -> int:
    """更新模型的所有字段，返回受影响行数"""
    # 根据主键定位，更新所有非主键字段

# 使用例
job.detail_text = "更新的 JD 内容"
job.detail_complete = True
rows_updated = update_model(conn, job)
```

#### 决策执行后的更新
```python
decision.authorized = True
decision.action_taken = True
decision.action_result = "success"
update_model(conn, decision)
```

### 删除操作

#### 通用删除
```python
def delete_model(conn, model: ModelMixin) -> int:
    """删除模型，返回受影响行数"""
    # 根据主键删除

# 使用例
delete_model(conn, job)  # 职位被删除，相关的 job_discoveries 因外键级联也会被删除
```

### 查询操作

#### 职位列表查询（灵活过滤）
```python
def list_jobs(
    conn,
    filters: Mapping[str, Any] | None = None,
    *,
    limit: int | None = None,
    offset: int = 0,
    order_by: str = "last_seen_at DESC",
    **filter_kwargs: Any
) -> list[dict[str, Any]]:
    """
    查询职位列表，支持多种过滤和排序
    
    支持的过滤字段：
    - 精确匹配：id, dedupe_key, platform, platform_job_id, title, 
               company, location, source_item, detail_complete
    - 模糊查询：title_contains, company_contains, location_contains
    
    支持的排序字段：id, first_seen_at, last_seen_at, updated_at, company, title
    """
    pass

# 使用例
# 查询平台为 boss 的职位
boss_jobs = list_jobs(conn, platform="boss", limit=10)

# 模糊查询公司名包含"字节"的职位
bytedance_jobs = list_jobs(conn, company_contains="字节", order_by="last_seen_at DESC")

# 查询已完成详情的职位
complete_jobs = list_jobs(conn, detail_complete=True, limit=20, offset=0)

# 组合过滤
filter_dict = {"platform": "boss", "detail_complete": True}
result = list_jobs(conn, filters=filter_dict, company_contains="互联网")
```

#### 待处理会话查询
```python
def get_pending_conversations(
    conn,
    platform: str | None = None
) -> list[dict[str, Any]]:
    """
    返回有未读消息或待发送草稿的会话
    
    返回的字段：
    - conversation_key, platform, contact_name, company, position
    - unread_inbound_count：未读入站消息数
    - pending_outgoing_text：待发送文本
    - last_read_at, updated_at
    """
    pass

# 使用例
# 所有平台的待处理会话
pending = get_pending_conversations(conn)

# 仅 boss 平台
boss_pending = get_pending_conversations(conn, platform="boss")

# 遍历处理
for conv in boss_pending:
    print(f"{conv['contact_name']} 在 {conv['company']} - 未读数：{conv['unread_inbound_count']}")
```

#### 操作汇总查询
```python
def get_operation_summary(
    conn,
    operation_id: str
) -> dict[str, Any] | None:
    """
    返回操作的汇总统计，或 None 如果操作不存在
    
    返回的字段：
    - operation_id, workflow_id, started_at, ended_at
    - decisions_made：决策总数
    - actions_executed：执行的动作数
    - trace_entries：追踪条目数
    - final_status, error_detail
    """
    pass

# 使用例
summary = get_operation_summary(conn, "op_20261205_001")
if summary:
    print(f"工作流 {summary['workflow_id']} 执行了 {summary['actions_executed']} 个动作")
    print(f"状态：{summary['final_status']}")
```

### 原始 SQL 查询

#### 执行读查询
```python
def _rows(conn, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
    """执行读查询，返回字典列表"""
    # 返回所有行

# 使用例
rows = _rows(conn, 
    "SELECT * FROM jobs WHERE platform = ? AND salary LIKE ?",
    ("boss", "%25K%")
)
```

---

## 四、常见使用场景

### 场景 1：创建新职位并记录发现
```python
from database import Job, JobDiscovery
from database.queries import open_db, transaction, insert_job

conn = open_db("data/job_agent.sqlite3")

with transaction(conn):
    # 1. 创建职位
    job = Job(
        platform="boss",
        platform_job_id="job_123",
        dedupe_key="boss_job_123_alibaba",
        title="高级 Python 工程师",
        company="阿里巴巴",
        salary="30K-50K",
        location="杭州",
        source_item="recommended"
    )
    job_id = insert_job(conn, job)
    
    # 2. 记录发现
    from database import JobDiscovery
    discovery = JobDiscovery(
        job_id=job_id,
        operation_id="op_123",
        source="recommended_list"
    )
    from database.queries import insert_model
    insert_model(conn, discovery)

conn.close()
```

### 场景 2：管理会话和消息
```python
from database import HRConversation, HRMessage
from database.queries import open_db, transaction, insert_conversation, insert_message

conn = open_db("data/job_agent.sqlite3")

with transaction(conn):
    # 1. 创建会话
    conv = HRConversation(
        conversation_key="boss_alice_alibaba_123",
        platform="boss",
        contact_name="Alice",
        company="阿里巴巴",
        position="高级 Python 工程师",
        job_id=123  # 关联职位
    )
    insert_conversation(conn, conv)
    
    # 2. 添加入站消息
    msg_in = HRMessage(
        message_key="msg_456_in",
        conversation_key="boss_alice_alibaba_123",
        platform="boss",
        direction="inbound",
        message_type="text",
        content="Hi，对你的职位感兴趣吗？"
    )
    insert_message(conn, msg_in)
    
    # 3. 更新会话最后消息
    conv.last_inbound_text = "Hi，对你的职位感兴趣吗？"
    from database.queries import update_model
    update_model(conn, conv)

conn.close()
```

### 场景 3：追踪工作流执行
```python
from database import OperationRecord, WorkflowDecision, TraceRecord
from database.queries import (
    open_db, transaction, insert_operation, insert_decision, 
    insert_trace, get_operation_summary
)

conn = open_db("data/job_agent.sqlite3")

with transaction(conn):
    # 1. 创建操作记录
    op = OperationRecord(
        operation_id="op_new_batch_001",
        platform="boss",
        workflow_id="new_job_batch_v1",
        worker_id="codex_instance_1"
    )
    insert_operation(conn, op)
    
    # 2. 创建决策
    decision = WorkflowDecision(
        operation_id="op_new_batch_001",
        workflow_id="new_job_batch_v1",
        decision_type="send_message",
        subject_type="job",
        subject_key="123",
        decision_value="Hi，我对这个职位感兴趣",
        authorized=False
    )
    decision_id = insert_decision(conn, decision)
    
    # 3. 授权后执行
    decision.authorized = True
    decision.action_taken = True
    decision.action_result = "success"
    from database.queries import update_model
    update_model(conn, decision)
    
    # 4. 记录设备操作
    trace = TraceRecord(
        trace_id="trace_789",
        operation_id="op_new_batch_001",
        action_name="send_message",
        device_call_type="adb_input",
        device_response="success",
        status="success",
        executed_at="2026-12-05T10:00:00",
        duration_ms=500
    )
    insert_trace(conn, trace)

# 查询操作汇总
summary = get_operation_summary(conn, "op_new_batch_001")
print(f"执行了 {summary['actions_executed']} 个动作")

conn.close()
```

---

## 五、关键约束

### 职责分离
- **device（D0-D4）**：设备操作、ADB、UI 读写
- **actions/boss（B0-B3）**：页面交互、动作组合、数据转换
- **database**：数据模型、持久化、查询接口
- **workflows**：工作流决策、LLM 调用（待实现）

### 实机验证规则
- B0 页面导航：✓ 已实机验证
- B1 职位读取：✓ 已实机验证
- B3 会话读取：✓ 已实机验证
- B2 消息发送：✗ 未实现
- B4 清理：✗ 未实现

### 决策与执行分离
```
决策记录创建 → authorized=False（等待授权）
           ↓
       授权检查 → authorized=True
           ↓
     执行动作 → action_taken=True
           ↓
    更新结果 → action_result="success"
```

---

## 六、扩展与开发

### 新增 BOSS 动作
参考 `docs/扩展指南_快速参考.md`：
1. 检查依赖链
2. 更新设计文档
3. 实施代码
4. 写测试
5. 实机验证
6. 合并与记录

### 新增数据模型
1. 在 `database/models.py` 定义 `@dataclass`
2. 在 `database/schema.sql` 添加表定义
3. 在 `database/queries.py` 添加查询接口
4. 更新测试

---

## 七、常见错误和避坑

| ❌ 错误 | ✓ 正确做法 |
|------|----------|
| 单测通过 = 完成 | 实机验证通过才算完成 |
| 在代码埋 TODO | 在文档标注「已知限制」 |
| 假设 B2 已实现 | 检查 `actions/boss/AGENTS.md` |
| 直接 SQL 操作 | 通过 `queries.py` 操作 |
| 忘记追踪 | 创建 `OperationRecord` + `TraceRecord` |
| 决策和执行混一起 | 先创建 WorkflowDecision（未授权）→ 授权 → 执行 |

---

## 八、快速链接

| 文档 | 位置 |
|-----|------|
| BOSS 动作完整设计 | `docs/BOSS直聘_第二层业务动作_设计说明.md` |
| 数据库 Schema | `database/schema.sql` |
| 数据库模型源码 | `database/models.py` |
| 数据库查询接口 | `database/queries.py` |
| 设备接口（D0-D3） | `docs/设备操作_第一层接口_实施计划.md` |
| 扩展指南 | `docs/扩展指南_快速参考.md` |
| 新职位批次工作流 | `docs/BOSS直聘_新职位批次工作流_实施计划.md` |
| 项目规则 | `AGENTS.md` |

---

## 九、获取帮助

- **不清楚某个 BOSS 动作** → 查第一节「BOSS 业务动作快速查询」
- **不知道用哪个数据模型** → 查第二节「数据库模型快速查询」
- **想要扩展功能** → 查「扩展与开发」或 `docs/扩展指南_快速参考.md`
- **需要实机验证** → 通知用户并得到确认后操作
