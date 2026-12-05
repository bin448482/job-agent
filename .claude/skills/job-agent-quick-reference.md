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

## 二、数据库模型快速查询

### 核心实体（9 个数据类）

#### Job（职位主表）
```python
@dataclass
class Job(ModelMixin):
    id: int                        # 主键
    dedupe_key: str                # 去重键
    platform: str                  # "boss" / "liepin"
    platform_job_id: str           # 平台职位 ID
    title: str                     # 职位标题
    salary: str                    # 薪资范围
    company: str                   # 公司名
    location: str                  # 工作地点
    recruiter: str                 # 招聘者名字
    detail_text: str               # JD 详情
    detail_complete: bool          # 详情是否完整
    source_item: str               # 来源（recommended/new_notice/etc）
    first_seen_at: str             # 首次发现
    last_seen_at: str              # 最后发现
    last_opened_at: str            # 最后打开
    continue_clicked_at: str       # 最后点击继续沟通
    communication_note: str        # 沟通备注
    created_at: str                # 创建时间
    updated_at: str                # 更新时间
```

#### HRConversation（会话主表）
```python
@dataclass
class HRConversation(ModelMixin):
    conversation_key: str          # 会话键（主键）
    platform: str                  # 平台
    contact_name: str              # 联系人名
    company: str                   # 公司名
    position: str                  # 职位名
    recruiter_id: str              # 招聘者 ID
    job_id: int                    # 关联职位 ID
    last_intent: str               # 最后交互意图
    last_inbound_text: str         # 最后入站消息
    last_outgoing_text: str        # 最后出站消息
    last_outgoing_at: str          # 最后出站时间
    pending_outgoing_text: str     # 待发送消息草稿
    pending_outgoing_at: str       # 草稿时间
    created_at: str                # 创建时间
    updated_at: str                # 更新时间
    last_read_at: str              # 最后读取时间
```

#### HRMessage（消息记录）
```python
@dataclass
class HRMessage(ModelMixin):
    id: int                        # 主键
    message_key: str               # 消息键
    conversation_key: str          # 会话键
    platform: str                  # 平台
    direction: str                 # inbound/outbound/system
    message_type: str              # text/rich/unknown
    content: str                   # 消息内容
    classification: str            # greeting/follow_up/etc
    reason_code: str               # 原因码
    observed_at: str               # 观察时间
    message_index: int             # 序号
    created_at: str                # 创建时间
    updated_at: str                # 更新时间
```

#### WorkflowDecision（工作流决策）
```python
@dataclass
class WorkflowDecision(ModelMixin):
    id: int                        # 主键
    operation_id: str              # 操作 ID
    workflow_id: str               # 工作流 ID
    decision_type: str             # send_message/skip/etc
    subject_type: str              # job/conversation
    subject_key: str               # 主体 ID
    decision_value: str            # 决策值（如消息内容）
    authorized: bool               # 是否授权
    authorization_note: str        # 授权备注
    action_taken: bool             # 是否执行
    action_result: str             # success/failed/etc
    action_at: str                 # 执行时间
    created_at: str                # 创建时间
    updated_at: str                # 更新时间
```

#### OperationRecord（操作追踪）
```python
@dataclass
class OperationRecord(ModelMixin):
    operation_id: str              # 主键（UUID）
    platform: str                  # 平台
    workflow_id: str               # 工作流 ID
    worker_id: str                 # 执行者 ID
    started_at: str                # 开始时间
    ended_at: str                  # 结束时间
    action_count: int              # 动作数
    decisions_count: int           # 决策数
    final_status: str              # success/failed/partial
    final_reason: str              # 失败原因
    error_detail: str              # 错误详情
    created_at: str                # 创建时间
```

#### 其他实体
- `JobDiscovery` — 职位发现记录
- `JobListingAlias` — 职位别名
- `TraceRecord` — 设备追踪
- `JobEvaluationHistory` — 职位评估历史

---

## 三、数据库查询接口

### 导入
```python
from database import Job, HRConversation, HRMessage, WorkflowDecision
from database import get_db_connection, execute_query
```

### 常用操作

#### 创建职位
```python
job = Job(
    platform="boss",
    platform_job_id="12345",
    title="Python 工程师",
    company="字节跳动",
    salary="25K-35K",
    source_item="recommended"
)
# db.insert(job)
```

#### 查询会话
```python
# conv = db.query_conversation_by_key("boss_alice_bytedance")
```

#### 创建工作流决策
```python
decision = WorkflowDecision(
    operation_id="op_001",
    workflow_id="new_job_batch_v1",
    decision_type="send_message",
    subject_type="job",
    subject_key="12345",
    decision_value="Hi, interested!",
    authorized=False
)
# db.insert(decision)
# 授权后执行
# decision.authorized = True
# decision.action_taken = True
# db.update(decision)
```

---

## 四、常见场景速查

### 场景 1：处理新职位批次
1. 读取 BOSS 职位列表（B1）→ `actions.read_job_list()`
2. 对每个职位去重 → `db.query_job_by_dedupe_key()`
3. 新职位创建 Job 记录 → `db.insert(Job(...))`
4. 记录职位发现 → `db.insert(JobDiscovery(...))`
5. LLM 评估（待实现）
6. 记录决策与执行结果 → `db.insert/update(WorkflowDecision)`

### 场景 2：管理会话
1. 读取会话列表（B3）→ `actions.read_conversation_list()`
2. 创建或查询会话 → `db.query_conversation_by_key()` 或 `db.insert()`
3. 打开聊天窗、读取消息（B3）
4. 保存消息记录 → `db.insert(HRMessage(...))`
5. 更新会话状态 → `db.update(conv)`

### 场景 3：追踪操作
1. 创建操作记录 → `db.insert(OperationRecord(...))`
2. 执行动作时创建追踪记录 → `db.insert(TraceRecord(...))`
3. 工作流做出决策 → `db.insert(WorkflowDecision(...))`
4. 完成后更新操作最终状态 → `db.update(op)`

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
