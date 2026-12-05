---
name: Job-Agent 快速参考
description: BOSS action 操作指南与数据库模型查询。快速了解 B0-B3 业务动作、数据模型、工作流决策和数据库查询接口。
metadata:
  opencode/autoinvoke: true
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

**详细设计：** 参考 reference `boss-actions` 和 `boss-api`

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

**详细设计：** 参考 reference `boss-actions` 和 `boss-api`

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

**已知限制：**
- 会话筛选面板未展开时看不到「未读/已读」标记
- 聊天身份核对优先使用会话 ID；无 ID 时用联系人名 + 公司
- 仅读取当前视口，不自动翻页
- **B2 发送消息、B4 清理未实现**

**详细设计：** 参考 reference `boss-actions` 和 `boss-api`

---

## 二、数据库模型快速查询

### 表清单（9 个表 + 2 个视图）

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

**视图：**
- `vw_pending_conversations` — 有未读消息或待发送草稿的会话
- `vw_operation_summary` — 操作的汇总统计（决策数、执行动作数、追踪条目数）

**完整定义：** 参考 reference `db-schema`

**数据模型代码：** 参考 reference `db-models`

---

## 三、数据库查询接口快速参考

### 导入

```python
from database.queries import (
    open_db, transaction,
    insert_model, update_model, delete_model,
    insert_job, insert_conversation, insert_message,
    insert_operation, insert_decision, insert_trace, insert_snapshot,
    list_jobs, get_pending_conversations, get_operation_summary
)
from database import Job, HRConversation, HRMessage, WorkflowDecision, OperationRecord, TraceRecord, PageSnapshot
```

### 常用操作示例

#### 创建职位并保存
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
        source_item="recommended"
    )
    job_id = insert_job(conn, job)
```

#### 查询职位列表
```python
# 查询平台为 boss 的职位，按最后发现时间排序
boss_jobs = list_jobs(conn, platform="boss", limit=10)

# 模糊查询公司名包含"字节"的职位
bytedance_jobs = list_jobs(conn, company_contains="字节", order_by="last_seen_at DESC")

# 查询已完成详情的职位
complete_jobs = list_jobs(conn, detail_complete=True, limit=20)
```

#### 获取待处理会话
```python
# 返回有未读消息或待发送草稿的会话
pending = get_pending_conversations(conn)

# 仅 boss 平台
boss_pending = get_pending_conversations(conn, platform="boss")
```

#### 操作汇总
```python
# 查询工作流执行统计
summary = get_operation_summary(conn, "op_20261205_001")
if summary:
    print(f"执行了 {summary['actions_executed']} 个动作")
```

**完整接口文档：** 参考 reference `db-queries`

---

## 四、常见使用场景

### 场景 1：处理新职位批次

```python
# 1. 导航到新职位列表（B0；new_notice 入口待实现）
page = actions.open_jobs("new_notice")

# 2. 读取当前视口职位（B1）
jobs = actions.read_job_list()

# 3. 逐个去重并保存职位、发现记录（B1 + database）
for job_card in jobs.items:
    existing = list_jobs(conn, dedupe_key=job_card.dedupe_key)

    if not existing:
        detail = actions.open_job(job_card.ref)
        job = Job(
            platform="boss",
            platform_job_id=job_card.platform_job_id,
            dedupe_key=make_dedupe_key(job_card),
            title=job_card.title,
            company=job_card.company,
            source_item="new_notice"
        )
        job_id = insert_job(conn, job)
        discovery = JobDiscovery(job_id=job_id, source="new_notice")
        insert_model(conn, discovery)
        actions.return_to("jobs")

# 4. 开启沟通并发送招呼（B2 待实现）
# actions.start_conversation(ref)
# actions.send_text(ref, greeting)

# 5. 达到目标或列表到底后关闭批次，写入 operation_records
```

### 场景 2：管理会话与消息

```python
# 1. 读取会话列表（B3）
conversations = actions.read_conversation_list()

# 2. 创建或查询会话
for conv_item in conversations.items:
    conv = HRConversation(
        conversation_key=make_conv_key(conv_item),
        platform="boss",
        contact_name=conv_item.contact_name,
        company=conv_item.company,
        job_id=conv_item.job_id
    )
    insert_conversation(conn, conv)
    
    # 3. 打开聊天窗、读取消息
    chat = actions.read_conversation()
    
    # 4. 保存消息
    for msg in chat.messages:
        hr_msg = HRMessage(
            conversation_key=conv.conversation_key,
            direction=msg.direction,
            message_type=msg.message_type,
            content=msg.content
        )
        insert_message(conn, hr_msg)
```

### 场景 3：追踪工作流执行

```python
from database import OperationRecord, WorkflowDecision, TraceRecord

# 1. 创建操作记录
op = OperationRecord(
    operation_id="op_new_batch_001",
    platform="boss",
    workflow_id="new_job_batch_v1",
    worker_id="codex_1"
)
insert_operation(conn, op)

# 2. 创建决策
decision = WorkflowDecision(
    operation_id="op_new_batch_001",
    decision_type="send_message",
    subject_type="job",
    subject_key="job_123",
    decision_value="Hi，我对这个职位感兴趣",
    authorized=False
)
decision_id = insert_decision(conn, decision)

# 3. 授权后执行
decision.authorized = True
decision.action_taken = True
decision.action_result = "success"
update_model(conn, decision)

# 4. 记录追踪
trace = TraceRecord(
    trace_id="trace_001",
    operation_id="op_new_batch_001",
    action_name="send_message",
    status="success"
)
insert_trace(conn, trace)
```

**详细场景代码：** 参考 reference `db-queries`

---

## 五、关键约束与原则

### 职责分离

- **device（D0-D3）**：设备操作、ADB、UI 读写 → 参考 `device-interface`
- **actions/boss（B0-B3）**：页面交互、动作组合、数据转换 → 参考 `boss-actions`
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
WorkflowDecision 创建 → authorized=False（等待授权）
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

参考 `extension-guide` 获取完整流程：
1. 检查依赖链（下层是否支持）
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
| 假设 B2 已实现 | 检查 `boss-actions` 验证 B2 状态 |
| 直接 SQL 操作 | 通过 `db-queries` 的查询接口操作 |
| 忘记追踪 | 创建 `OperationRecord` + `TraceRecord` |
| 决策和执行混一起 | 先创建 WorkflowDecision（未授权）→ 授权 → 执行 |

---

## 八、获取帮助

- **不清楚某个 BOSS 动作** → 查第一节或参考 `boss-actions`
- **不知道用哪个数据模型** → 查第二节或参考 `db-models`
- **想要扩展功能** → 参考 `extension-guide`
- **需要实机验证** → 通知用户并得到确认后操作（见项目 AGENTS.md）
- **需要工作流设计** → 参考 `new-job-workflow`

---

## 九、快速链接

| Reference | 用途 |
|-----------|------|
| `boss-actions` | BOSS 层业务动作完整设计与校准 |
| `boss-api` | BossActions facade 源码 |
| `db-schema` | 数据库 SQL DDL 定义 |
| `db-models` | 数据模型 dataclass 定义 |
| `db-queries` | 数据库查询接口源码 |
| `device-interface` | 设备接口（D0-D3）实施计划 |
| `extension-guide` | 扩展指南与流程 |
| `new-job-workflow` | 新职位批次工作流设计 |
