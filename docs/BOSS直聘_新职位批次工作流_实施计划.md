# BOSS 新职位批次工作流实施计划

> 用途：实现参考 skill `handle-new-job-batch` 对应的 BOSS 一次性新职位批次：探测新职位通知、读取并去重 JD、评估、开启沟通、发送话术并核验结果。只做这一个工作流，不设计未读回复、清理、定时或多平台通用流程。

- 日期：2026-12-05
- 状态：待审核；尚未实现，未做实机验证。
- 参考：只读 `D:/0-development/works/android-job-application/skills/handle-new-job-batch` 及其入口说明；未读取参考项目数据库、聊天、凭据或个人事实。
- 平台：BOSS 专属。猎聘 UI 与 BOSS 不同，不套用本流程。
- 依赖：D0–D3 设备接口、B0 导航、B1 职位读取。B0 的新职位通知入口、B2 沟通/发送和 LLM 调用尚未实现。
- 测试规则：开发期单元测试作为临时本地文件，不提交到项目；工作流是否通过只以实机验证结果判断。

## 1 范围

一次调用对应一次新职位突发批次，结束不续跑：

```text
探测新职位通知 → 打开新职位列表 → 逐屏读取
→ 本机去重 → 打开详情 → 保存 JD → 评估
→ 符合则开启沟通 → 发送话术 → 核验结果
→ 下一条或安全收尾
```

明确不做：

- 不扫描/回复未读 HR；
- 不清理会话；
- 不做定时、心跳、自动轮询；
- 不做跨平台通用工作流；
- 不内置固定招呼模板或旧项目资源话术；
- 不在结果未知时重试同一职位或同一批次。

## 2 与参考 skill 的对应

| 参考 skill | 本工作流 |
|---|---|
| `job-search run --mode new_job` | `run_new_job_batch(...)`，一次调用一个批次 |
| 运行前 `llm validate` | 进入手机动作前校验 LLM 配置；无效则停止 |
| 32 位十六进制 `operation_id` | 保留，关联运行、trace、记录和报告 |
| 探测新职位通知 | B0 `open_jobs(new_notice)`；当前未实现 |
| 职位身份核对、查重入库 | `jobs` 去重键 + `job_listing_aliases` + `job_discoveries` |
| LLM 生成推荐选择与资源话术 | 外部 `evaluate` / `compose_message` 函数；失败不发固定模板 |
| 批次额度、每日额度、冷却 | 运行参数 + 本机记录；数值由用户确定 |
| 动作结果核验 | 沟通证据、新增我方消息证据；未知就停止 |
| 同 operation 恢复与恢复请求 | 简化为新运行先读本机记录和手机现状，不盲目重放 |
| 只汇报可核实事实 | 沟通已开启不等于简历已投递；界面已发送不等于 HR 已读 |

## 3 当前能力与缺口

| 能力 | 当前状态 | 对本工作流的影响 |
|---|---|---|
| 设备 D0–D3 | 已实现，部分实机验证 | 可使用 |
| B0 导航/打开消息 | 已实现并只读冒烟 | 可使用 |
| B0 `open_jobs(new_notice)` | 未实现，返回 `source_unverified` | **阻塞通知入口** |
| B1 职位列表/详情 | 已实现并只读冒烟 | 可使用 |
| B2 开启沟通/发送文本 | 未实现 | **阻塞沟通和话术发送** |
| LLM 配置 | `.env` 已预留键，无客户端 | **阻塞评估/话术生成** |
| 数据库表 | 已实现 | 可使用 |

结论：完整工作流必须补齐 **新职位通知入口、B2 沟通/发送、LLM 调用** 才能实机跑通。先做列表/详情/去重只能算中间切片，不能算本工作流通过。

## 4 流程

```mermaid
flowchart TD
    A[开始] --> B{设备/配置/额度检查}
    B -- 不通过 --> S[skipped<br/>保留原因]
    B -- 通过 --> C[探测新职位通知]
    C -- 无通知 --> S2[skipped / no_new_job_notification]
    C -- 有通知 --> D[打开新职位列表]
    D --> E[读取当前视口]
    E --> F{本机已存在?}
    F -- 是 --> G[记录发现]
    G --> H{当前视口还有卡片?}
    F -- 否 --> I[打开详情并保存 JD]
    I --> J{评估通过?}
    J -- 否 --> H
    J -- 是 --> K[先生成话术]
    K -- 失败 --> P[paused<br/>不开启沟通]
    K -- 成功 --> L[开启沟通]
    L --> M[发送话术]
    M --> N{结果核验}
    N -- 未知 --> P
    N -- 已核验 --> H
    H -- 是 --> E
    H -- 否 --> Q{达到目标/到底/超时?}
    Q -- 否 --> R[滚动列表]
    R --> E
    Q -- 是 --> T[收尾并输出报告]
    P --> T
    S --> T
    S2 --> T
```

说明：

- 话术先生成，避免话术失败却已经开启沟通。
- 每次打开详情或进入聊天后，返回职位列表并重新读取，不复用旧坐标。
- 任何身份冲突、结果未知或设备异常都进入 `paused`，保留现场，不继续下一职位。

## 5 步骤合同

| 步骤 | 调用 | 成功依据 | 失败/停止 |
|---|---|---|---|
| 前置检查 | `get_state`、LLM 校验、额度/冷却查询 | 设备 ready、配置有效、允许运行 | `skipped` 或 `paused`，不进入手机动作 |
| 探测通知 | `open_messages` → 识别“发布了新职位” → `open_jobs(new_notice)` | 到达新职位列表 | 无通知 `skipped`；入口失效 `paused`，不换推荐来源冒充 |
| 读列表 | `read_job_list` / `scroll_jobs("down")` | 返回当前视口和边界证据 | 空列表、骨架、连续无变化分别处理 |
| 去重 | `jobs` + `job_listing_aliases` + `job_discoveries` | 唯一等价记录或明确首次 | 多个等价记录 → `paused/identity_ambiguous` |
| 读详情 | `open_job(ref)` → `read_job_detail` → `return_to("jobs")` | 详情身份与列表一致 | 不一致/读不到 → `paused` |
| 保存 | `jobs` + `job_discoveries` 同一事务 | 写库成功 | 写库失败 → `paused`，不继续点击 |
| 评估 | `evaluate(detail)` | 返回合法接受/拒绝决定 | 无决定/非法输出 → `paused` |
| 生成话术 | `compose_message(detail)` | 返回非空、符合用户约束的文本 | 失败/空文本 → `paused`，不开启沟通 |
| 开启沟通 | B2 `start_conversation(ref)` | 明确进入目标聊天或新建沟通 | 结果未知 → `paused` |
| 发送 | B2 `send_text(ref, text)` | 页面出现新增我方消息 | 结果未知 → `paused`，不重发 |
| 核验 | 返回列表/聊天证据 | 职位、联系人、消息方向对应 | 不确认 → `unknown`，保留现场 |
| 收尾 | `operation_records` + 单行 JSON | 状态和计数可核实 | — |

## 6 去重、身份与记录

- 去重键：规范化 `title + company`；`location` 不参与唯一键，但保留字段。
- 公司简称/全称、标题 `&@` 徽标、招聘者“· 角色”后缀，使用动作层已有规范化，工作流不另写一套。
- 列表与详情标题不一致、公司为空且无别名、同一键命中多条记录：不猜，`paused`。
- 每次发现写 `job_discoveries`，同一 `(job_id, operation_id)` 只写一条。
- 沟通/发送前先写 `workflow_decisions` 的 `pending` 意图，动作后再写 `performed/unknown`；只读步骤不写决定记录。
- 每次运行写 `operation_records`；`operation_id` 为 32 位小写十六进制。
- trace 记录动作和设备调用关联，不写聊天正文。

## 7 额度、冷却与停止

| 参数 | 含义 |
|---|---|
| `max_jobs` | 本次最多处理多少个新职位 |
| `daily_limit` | 本机自然日最多开启多少次沟通 |
| `cooldown_minutes` | 上次沟通后多少分钟内不再沟通 |
| `max_seconds` | 本次运行总预算 |

- 数值由用户确定，不继承参考项目 20/40/60 分钟等旧默认。
- 达到 `max_jobs`、列表到底、连续无变化或时间预算耗尽时正常收尾。
- 本机已有未完成批次/未知发送结果时，先停下核对，不新开批次。
- 可自动结束的原因仅：`time_budget_reached`、`no_more_jobs`、`daily_limit_reached`、`no_new_job_notification`。
- 设备断连、锁屏、多设备、身份冲突、沟通/发送结果未知、LLM 失败：`paused`，不重试、不换下一个目标。

## 8 结果与报告

单行 JSON 至少包含：

```json
{
  "operation_id": "32位小写十六进制",
  "workflow": "new_jobs",
  "status": "completed|skipped|paused|failed",
  "reason": "可选原因码",
  "jobs_seen": 0,
  "new_jobs": 0,
  "details_read": 0,
  "evaluated": 0,
  "contacts_started": 0,
  "messages_sent": 0,
  "errors": []
}
```

- `new_jobs` 只统计身份唯一且保存成功的新职位。
- `contacts_started` 只统计有页面证据的沟通；打开已有聊天不算新沟通。
- `messages_sent` 只统计本轮新增我方消息。
- 不报告“HR 已读”“简历已投递”等无法从页面证明的事实。
- 只汇报能由运行记录、trace 和实机现场核实的结果。

## 9 模块与接口

建议最小结构，不建通用引擎：

```text
workflows/
  boss/
    __init__.py
    new_jobs.py     本工作流：run_new_job_batch + 结果类型
  records.py        职位 upsert、发现、决定、运行收尾
  llm.py            可选的配置校验、评估、话术生成
  context.py        RunContext：设备、数据库、预算、operation_id、trace
```

入口：

```python
def run_new_job_batch(
    ctx: RunContext,
    actions: BossActions,
    *,
    evaluate: Callable[[JobDetail], JobDecision],
    compose_message: Callable[[JobDetail], str],
    max_jobs: int,
    daily_limit: int,
    cooldown_minutes: int,
) -> NewJobBatchResult:
    """执行一次 BOSS 新职位批次；评估或话术不可用时不开启沟通。"""
```

- `evaluate` 和 `compose_message` 必须显式传入；不提供时前置检查失败，不静默降级为固定模板。
- 平台动作由参数传入，不塞进共享上下文。
- 旧的 `workflows/decision.py`、`handlers.py` 通用决定管线在实施时替换；是否立即删除旧文件另行确认。

## 10 实施顺序

| 阶段 | 内容 | 实机验证 |
|---|---|---|
| P0 | B0 新职位通知探测/打开、列表/详情/去重/保存 | 无通知、正常通知、通知失效 |
| P1 | B2 开启沟通、发送文本、结果核验 | 新沟通、已有沟通、结果未知 |
| P2 | LLM 校验、职位评估、话术生成 | 配置无效、输出非法、正常生成 |
| P3 | 组装 `run_new_job_batch` | 完整批次 |

P0 只有读取，不能算本工作流通过；P3 实机跑通后才算。

## 11 验证

开发期用合成 XML、临时 SQLite、fake actions 做临时检查，文件不提交：

- 通知缺失/失效、列表骨架、连续无变化、到底证据；
- 本机已存在、别名、多个等价记录、详情身份冲突；
- 评估拒绝、话术生成失败不开启沟通；
- 沟通/发送结果未知时停止，不重试；
- 额度/冷却边界、自然日切换；
- 单行 JSON 和 operation/trace 关联。

实机通过标准：

1. 无新职位通知 → `skipped/no_new_job_notification`，不产生手机副作用。
2. 有通知 → 进入新职位列表，读到至少 3 个职位。
3. 已存在职位不重复保存/沟通；新职位详情身份一致。
4. 用户指定或模型生成的话术能发送，页面能找到新增我方消息。
5. 结果未知时停止并保留现场，不重试、不换下一条。
6. 额度/冷却生效时如实 skip。

实机前通知用户并取得手机使用确认；发送的职位和文本必须由用户本轮明确指定。离线/mock 全绿不算通过。

## 12 待确认

1. `max_jobs`、`daily_limit`、`cooldown_minutes` 取什么值？
2. 职位评估和话术由当前 Codex/OpenCode 现场决定，还是由 `workflows/llm.py` 调模型？
3. 开启沟通后是否必须发送补充话术？平台自动招呼与本轮话术如何分别记录？
4. 首版是否只支持 `new_notice`，在入口实现前不运行；还是允许明确指定推荐来源作为调试入口（但不能称为新职位）？
5. 旧的 `workflows/decision.py`、`handlers.py` 是否在同一变更中删除？
