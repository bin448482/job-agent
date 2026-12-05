# BOSS 业务动作（B0–B3）

本文是 `job-agent-quick-reference` skill 的 BOSS 动作详细参考。`SKILL.md` 只保留入口和限制。

## B0 页面导航

入口：`BossActions(device).inspect_page()` 等。

| 方法 | 功能 | 返回 | 说明 |
|---|---|---|---|
| `inspect_page(*, timeout_s)` | 识别当前页面 | `PageState` | 页面种类、包名、Activity、标记 |
| `enter_app(*, timeout_s)` | 进入 BOSS APP | - | 启动 `com.hpbr.bosszhipin` |
| `open_jobs(source, *, timeout_s)` | 打开职位列表 | `ListPage[Job]` | source: `recommended` / `new_notice` / `new_tab`；仅 `recommended` 实现 |
| `open_messages(*, timeout_s)` | 打开消息列表 | `ListPage[Conversation]` | 切到消息页 |
| `return_to(target, *, timeout_s)` | 返回指定页面 | - | target: `jobs` / `messages` |

页面类型（`PageKind`）：`HOME` / `JOBS` / `JOB_DETAIL` / `MESSAGES` / `CHAT` / `DIALOG` / `LOGIN` / `UNKNOWN`。

已知限制：

- 底部导航点击偶发被页面过渡吞掉，会重试一次。
- 仅支持 `recommended` 职位来源；`new_notice` / `new_tab` 未实现。

## B1 职位读取

入口：`BossActions(device).read_job_list()` 等。

| 方法 | 功能 | 返回 | 说明 |
|---|---|---|---|
| `read_job_list(*, timeout_s)` | 读取当前视口职位 | `ListPage[JobCard]` | 不声称全量 |
| `scroll_jobs(direction, *, timeout_s)` | 滚动职位列表 | `ListPage[JobCard]` | direction: `up` / `down` |
| `open_job(ref, *, timeout_s)` | 打开职位详情 | - | ref 是 JobCard 引用 |
| `read_job_detail(*, timeout_s)` | 读取当前详情视口 | `JobDetail` | 不声称完整 JD |

数据模型：

```python
@dataclass
class JobCard:
    platform_job_id: str   # 平台职位 ID
    title: str             # 规范化后的标题
    salary: str
    company: str           # 列表简称
    location: str
    recruiter: str

@dataclass
class JobDetail:
    # 包含 JobCard 字段，另加：
    detail_text: str
    detail_complete: bool
```

已知限制：

- 只返回当前视口，不自动翻页获取完整 JD。
- 列表公司简称与详情全称互含时不算冲突。
- 标题已去掉 `&@` 徽标。

## B3 会话读取

入口：`BossActions(device).read_conversation_list()` 等。

| 方法 | 功能 | 返回 | 说明 |
|---|---|---|---|
| `set_conversation_filter(mode, *, timeout_s)` | 设置会话筛选 | - | mode: `all` / `unread` / `read` 或实际标签 |
| `read_conversation_list(*, timeout_s)` | 读取当前视口会话 | `ListPage[ConversationItem]` | 不自动翻页 |
| `scroll_conversations(direction, *, timeout_s)` | 滚动会话列表 | `ListPage[ConversationItem]` | direction: `up` / `down` |
| `open_conversation(ref, *, timeout_s)` | 打开会话 | - | ref 是 ConversationItem 引用 |
| `read_conversation(*, timeout_s)` | 读取当前聊天视口 | `ChatPage` | 聊天历史、身份信息 |
| `scroll_conversation(direction, *, timeout_s)` | 滚动聊天历史 | `ChatPage` | direction: `up` / `down` |

已知限制：

- 筛选面板未展开时看不到未读/已读标记。
- 聊天身份优先用会话 ID；无 ID 时用联系人名 + 公司。
- 只读当前视口，不自动翻页。
- B2 发送消息、B4 清理未实现。

## 相关入口

- 设计说明：[`../../../docs/BOSS直聘_第二层业务动作_设计说明.md`](../../../docs/BOSS直聘_第二层业务动作_设计说明.md)
- 统一 facade：[`../../../actions/boss/actions.py`](../../../actions/boss/actions.py)
- 设备接口：[`../../../docs/设备操作_第一层接口_实施计划.md`](../../../docs/设备操作_第一层接口_实施计划.md)
