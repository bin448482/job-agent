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

#### 1. Job（职位主表）

```python
@dataclass
class Job(ModelMixin):
    """去重后的职位列表记录"""
    id: int                        # 主键
    dedupe_key: str                # 去重键（平台+职位 ID+公司）
    platform: str                  # 平台（"boss" / "liepin"）
    platform_job_id: str           # 平台职位 ID
    title: str                     # 职位标题
    salary: str                    # 薪资（如 "15K-25K"）
    company: str                   # 公司名
    location: str                  # 工作地点
    recruiter: str                 # 招聘者名字
    detail_text: str               # JD 详情文本
    detail_complete: bool          # 详情是否完整
    source_item: str               # 来源（如 "recommended" / "new_notice"）
    first_seen_at: str             # 首次发现时间
    last_seen_at: str              # 最后发现时间
    last_opened_at: str            # 最后打开时间
    continue_clicked_at: str       # 最后点击「继续沟通」的时间
    communication_note: str        # 沟通备注
    created_at: str                # 创建时间
    updated_at: str                # 更新时间
```

**查询接口：**
```python
# 创建或查询职位
job = Job(title="Python 工程师", company="字节", salary="25K-35K")
# 保存到数据库
# db.save(job)

# 通过去重键查询
# job = db.query_job_by_dedupe_key(platform, platform_job_id, company)
```

---

#### 2. JobDiscovery（职位发现记录）

```python
@dataclass
class JobDiscovery(ModelMixin):
    """职位在某个列表/源中的发现记录"""
    id: int                        # 主键
    job_id: int                    # 对应 Job 的 ID
    operation_id: str              # 操作 ID（追踪来源）
    discovered_at: str             # 发现时间
    source: str                    # 来源（如 "recommended_list"）
    created_at: str                # 创建时间
```

---

#### 3. JobListingAlias（职位别名）

```python
@dataclass
class JobListingAlias(ModelMixin):
    """平台特定的职位标签别名"""
    alias_key: str                 # 别名键（平台+标题+公司）
    listing_title: str             # 列表显示的标题
    listing_company: str           # 列表显示的公司名
    platform: str                  # 平台
    job_id: int                    # 对应的 Job ID
    created_at: str                # 创建时间
    updated_at: str                # 更新时间
```

**用途：** 处理同一职位在不同平台、不同时间的标题/公司名差异

---

#### 4. HRConversation（会话主表）

```python
@dataclass
class HRConversation(ModelMixin):
    """与招聘者的会话记录"""
    conversation_key: str          # 会话唯一键（平台+联系人+公司）
    platform: str                  # 平台
    contact_name: str              # 联系人名字
    company: str                   # 公司名
    position: str                  # 职位名
    recruiter_id: str              # 招聘者 ID
    job_id: int                    # 关联的 Job ID
    last_intent: str               # 最后交互意图（如 "technical_question"）
    last_inbound_text: str         # 最后一条入站消息
    last_outgoing_text: str        # 最后一条出站消息
    last_outgoing_at: str          # 最后出站时间
    pending_outgoing_text: str     # 待发送的消息草稿
    pending_outgoing_at: str       # 草稿创建时间
    created_at: str                # 会话创建时间
    updated_at: str                # 最后更新时间
    last_read_at: str              # 最后读取时间
```

**查询接口：**
```python
# 创建会话
conv = HRConversation(
    conversation_key="boss_alice_bytedance",
    platform="boss",
    contact_name="Alice",
    company="ByteDance"
)
# db.save(conv)

# 查询会话
# conv = db.query_conversation_by_key("boss_alice_bytedance")
```

---

#### 5. HRMessage（消息记录）

```python
@dataclass
class HRMessage(ModelMixin):
    """单条 HR 消息"""
    id: int                        # 主键
    message_key: str               # 消息唯一键
    conversation_key: str          # 对应会话 ID
    platform: str                  # 平台
    direction: str                 # 方向（"inbound" / "outbound" / "system"）
    message_type: str              # 类型（"text" / "rich" / "unknown"）
    content: str                   # 消息内容
    classification: str            # 分类（如 "greeting" / "follow_up"）
    reason_code: str               # 原因码（用于自动回复决策）
    observed_at: str               # 观察/接收时间
    message_index: int             # 在会话中的序号
    created_at: str                # 创建时间
    updated_at: str                # 更新时间
```

**方向（direction）：**
- `inbound`：招聘者发来的消息
- `outbound`：我们发出的消息
- `system`：系统通知

---

#### 6. WorkflowDecision（工作流决策）

```python
@dataclass
class WorkflowDecision(ModelMixin):
    """工作流做出的一个决策及其执行结果"""
    id: int                        # 主键
    operation_id: str              # 操作 ID
    workflow_id: str               # 工作流 ID（如 "new_job_batch_v1"）
    decision_type: str             # 决策类型（如 "send_message" / "skip"）
    subject_type: str              # 主体类型（"job" / "conversation"）
    subject_key: str               # 主体 ID（job_id 或 conversation_key）
    decision_value: str            # 决策值（如消息内容或原因）
    authorized: bool               # 是否被授权执行
    authorization_note: str        # 授权备注
    action_taken: bool             # 是否真的执行了
    action_result: str             # 执行结果（如 "success" / "failed"）
    action_at: str                 # 执行时间
    created_at: str                # 决策创建时间
    updated_at: str                # 决策更新时间
```

**使用场景：** 工作流想要发送消息时，先创建决策记录 → 等待授权 → 执行 → 记录结果

---

#### 7. OperationRecord（操作记录）

```python
@dataclass
class OperationRecord(ModelMixin):
    """工作流/动作的顶层操作记录"""
    operation_id: str              # 操作 ID（主键，如 UUID）
    platform: str                  # 平台
    workflow_id: str               # 工作流 ID
    worker_id: str                 # 执行者 ID
    started_at: str                # 开始时间
    ended_at: str                  # 结束时间
    action_count: int              # 执行的动作数
    decisions_count: int           # 做出的决策数
    final_status: str              # 最终状态（"success" / "failed" / "partial"）
    final_reason: str              # 失败原因
    error_detail: str              # 错误详情
    created_at: str                # 创建时间
```

**用途：** 追踪整个工作流的执行过程

---

#### 8. TraceRecord（追踪记录）

```python
@dataclass
class TraceRecord(ModelMixin):
    """单次设备/UI 操作的追踪记录"""
    id: int                        # 主键
    trace_id: str                  # 追踪 ID
    operation_id: str              # 对应操作 ID
    action_name: str               # 动作名（如 "tap_button"）
    device_call_type: str          # 设备调用类型（"adb_shell" / "screenshot"）
    device_call_command: str       # 命令（如 "adb shell input tap 500 600"）
    device_response: str           # 响应摘要（不保存正文）
    status: str                    # 状态（"success" / "failed" / "timeout"）
    created_at: str                # 创建时间
```

---

#### 9. JobEvaluationHistory（职位评估历史）

```python
@dataclass
class JobEvaluationHistory(ModelMixin):
    """职位评估决策历史"""
    id: int                        # 主键
    job_id: int                    # 职位 ID
    operation_id: str              # 操作 ID
    evaluation_type: str           # 评估类型（如 "auto_llm"）
    result: str                    # 结果（如 "interested" / "skip"）
    reasoning: str                 # 推理过程（JSON）
    created_at: str                # 创建时间
```

---

### 视图（2 个）

| 视图 | 用途 |
|-----|------|
| `v_recent_jobs` | 最近 7 天发现的职位 + 发现次数 |
| `v_conversation_job_summary` | 会话与对应职位的概览 |

**查询例子：**
```sql
-- 最近 7 天的热门职位
SELECT job_id, title, company, COUNT(*) as discovery_count
FROM v_recent_jobs
GROUP BY job_id
ORDER BY discovery_count DESC
LIMIT 10;

-- 会话与职位的对应关系
SELECT conversation_key, contact_name, j.title, j.company
FROM v_conversation_job_summary
JOIN jobs j ON job_id = j.id;
```

---

## 三、数据库查询接口快速参考

### 导入

```python
from database import (
    Job, JobDiscovery, HRConversation, HRMessage,
    WorkflowDecision, OperationRecord, TraceRecord,
    get_db_connection, execute_query
)
```

### 常用操作

#### 创建/保存

```python
# 创建职位
job = Job(
    platform="boss",
    platform_job_id="12345",
    title="Python 工程师",
    company="字节跳动",
    salary="25K-35K",
    location="北京",
    source_item="recommended"
)

# 保存到数据库
# db.insert(job)
# 或更新
# db.update(job)
```

#### 查询

```python
# 查询职位（通过去重键）
# job = db.query_job_by_dedupe_key(
#     platform="boss",
#     platform_job_id="12345",
#     company="字节跳动"
# )

# 查询会话
# conv = db.query_conversation_by_key("boss_alice_bytedance")

# 查询消息
# messages = db.query_messages_by_conversation("boss_alice_bytedance")
```

#### 工作流决策

```python
# 创建决策记录
decision = WorkflowDecision(
    operation_id="op_20261205_001",
    workflow_id="new_job_batch_v1",
    decision_type="send_message",
    subject_type="job",
    subject_key="12345",
    decision_value="Hi, interested!",
    authorized=False
)
# db.insert(decision)

# 更新为已授权
# decision.authorized = True
# db.update(decision)

# 执行后更新结果
# decision.action_taken = True
# decision.action_result = "success"
# db.update(decision)
```

---

## 四、工作流集成快速参考

### 操作记录的典型流程

```python
from database import OperationRecord

# 1. 工作流启动时创建操作记录
op = OperationRecord(
    operation_id="op_20261205_new_batch_001",
    platform="boss",
    workflow_id="new_job_batch_v1",
    worker_id="codex_instance_1"
)
# db.insert(op)

# 2. 工作流执行期间更新动作计数
# 每执行一个动作（如读取职位列表）
op.action_count += 1
# db.update(op)

# 3. 每做出一个决策（如「是否发送消息」）
op.decisions_count += 1
# db.update(op)

# 4. 工作流完成时填写最终状态
op.ended_at = _now()
op.final_status = "success"  # 或 "failed" / "partial"
op.final_reason = "All jobs processed" if op.final_status == "success" else "Network timeout"
# db.update(op)
```

### 决策与执行的分离

```python
# 阶段 1：工作流做出决策（不执行）
decision = WorkflowDecision(
    operation_id="op_001",
    decision_type="send_message",
    subject_type="job",
    subject_key="job_12345",
    decision_value="您好，我对这个职位感兴趣",
    authorized=False  # 等待授权
)
# db.insert(decision)

# 阶段 2：授权系统或人类确认
# user_input = input("Send message? (y/n)")
# if user_input == "y":
decision.authorized = True
# db.update(decision)

# 阶段 3：执行系统根据授权状态执行
# if decision.authorized:
#     result = send_message(decision.subject_key, decision.decision_value)
decision.action_taken = True
decision.action_result = "success" if result else "failed"
# db.update(decision)
```

---

## 五、常见场景速查

### 场景 1：处理新职位批次

```
1. 读取 BOSS 职位列表（B1）
   actions.read_job_list() → JobCard[]

2. 对每个职位去重
   db.query_job_by_dedupe_key() → Job | None

3. 新职位创建 Job 记录
   db.insert(Job(...))

4. 记录职位发现
   db.insert(JobDiscovery(job_id, source="recommended"))

5. LLM 评估（待实现）
   评估→决策→授权→发送消息

6. 记录决策与执行结果
   db.insert/update(WorkflowDecision)
```

### 场景 2：管理会话

```
1. 读取会话列表（B3）
   actions.read_conversation_list() → ConversationItem[]

2. 创建或查询会话记录
   db.query_conversation_by_key() → HRConversation | None
   或 db.insert(HRConversation(...))

3. 打开聊天窗、读取消息（B3）
   actions.open_conversation()
   actions.read_conversation() → ChatPage

4. 保存消息记录
   db.insert(HRMessage(direction="inbound", ...))

5. 更新会话状态
   conv.last_inbound_text = "..."
   db.update(conv)
```

### 场景 3：追踪操作与决策

```
1. 创建顶层操作记录
   db.insert(OperationRecord(operation_id="op_001", ...))

2. 执行动作时创建追踪记录
   db.insert(TraceRecord(operation_id="op_001", action_name="tap_button", ...))

3. 工作流做出决策
   db.insert(WorkflowDecision(operation_id="op_001", ...))

4. 完成后更新操作最终状态
   op.ended_at = _now()
   op.final_status = "success"
   db.update(op)
```

---

## 六、扩展与开发

### 新增 BOSS 动作（B2、B4 等）

参考 `docs/扩展指南_快速参考.md`：

1. **检查依赖链** — 下层（device）是否支持
2. **更新设计文档** — 在 `docs/BOSS直聘_第二层业务动作_设计说明.md` 中添加
3. **实施代码** — 在 `actions/boss/` 中添加方法
4. **写测试** — `tests/test_boss_b<n>.py`
5. **实机验证** — 必须真操作真实设备
6. **合并与记录** — 更新 AGENTS.md

### 新增数据模型

如果需要新增数据表（如用户偏好、黑名单等）：

1. 在 `database/models.py` 中定义新的 `@dataclass`
2. 在 `database/schema.sql` 中添加对应表定义
3. 更新 `database/queries.py` 中的查询接口
4. 更新 `database/AGENTS.md`
5. 写对应的单元测试

---

## 七、常见错误和避坑

| ❌ 常见错误 | ✓ 正确做法 |
|----------|----------|
| 单测通过就宣称完成 | 实机验证通过才算完成 |
| 在代码里埋 TODO | 在设计文档里标注「已知限制」 |
| 假设 B2 已实现 | 检查 `actions/boss/AGENTS.md` 验证 B2 状态 |
| 直接对数据库 SQL 操作 | 通过 `queries.py` 的查询接口操作 |
| 忘记记录操作追踪 | 创建 `OperationRecord` 和 `TraceRecord` |
| 决策和执行混在一起 | 先创建 `WorkflowDecision`（未授权） → 授权 → 执行 |

---

## 八、快速链接

| 文档 | 位置 |
|-----|------|
| BOSS 动作完整设计 | `docs/BOSS直聘_第二层业务动作_设计说明.md` |
| 数据库 Schema | `database/schema.sql` |
| 数据库模型源码 | `database/models.py` |
| 数据库查询接口源码 | `database/queries.py` |
| 设备接口（D0-D3） | `docs/设备操作_第一层接口_实施计划.md` |
| 扩展指南 | `docs/扩展指南_快速参考.md` |
| 新职位批次工作流 | `docs/BOSS直聘_新职位批次工作流_实施计划.md` |

---

## 九、关键约束与原则

### 职责分离

- **device（第一层）**：设备操作、ADB、UI 读写
- **actions/boss（第二层）**：BOSS 页面交互、动作组合、数据转换
- **database**：数据模型、持久化、查询接口
- **workflows**：工作流决策、LLM 调用、授权逻辑（待实现）

### 实机验证规则

- B0 页面导航：已实机验证 ✓
- B1 职位读取：已实机验证 ✓
- B3 会话读取：已实机验证 ✓
- B2 消息发送：**未实现** ✗
- B4 清理：**未实现** ✗

### 数据库操作规则

- 所有查询通过 `database/queries.py` 进行
- 不直接执行 SQL；确有需要时在 `queries.py` 中添加新接口
- 所有模型支持 `as_dict()` 和 `from_dict()` 序列化
- 决策与执行分离；不在工作流中直接修改数据库

---

## 十、获取帮助

- **不清楚 BOSS 动作的能力**？查第一节「BOSS 业务动作快速查询」
- **不知道用哪个数据模型**？查第二节「数据库模型快速查询」
- **想要扩展 BOSS 动作**？查第九部分「关键约束与原则」和 `docs/扩展指南_快速参考.md`
- **需要实机验证**？通知用户并得到确认后操作（见项目根 AGENTS.md 第五节）
