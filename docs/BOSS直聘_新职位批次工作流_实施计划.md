# BOSS 新职位批次工作流实施计划

> 用途：实现参考项目 `skills/handle-new-job-batch` 对应的 BOSS 一次性新职位批次。流程是：导航到新职位列表，依次打开新职位，保存职位记录，开启沟通并发送招呼，处理完或安全停止后关闭批次。只做这一个工作流。

- 日期：2026-12-05
- 状态：代码/临时检查完成，未实机验证。
- 参考：只读 `D:/0-development/works/android-job-application/skills/handle-new-job-batch`、`scripts/job_search/runner.py`、`scripts/jobs/batch.py`、`scripts/jobs/enroll.py` 和 `scripts/jobs/batch_store.py`。
- 平台：BOSS 专属。
- 依赖：D0–D3、B0 导航、B1 职位读取；本任务已补 B0 新职位通知入口与 B2 沟通/发送离线实现。
- 测试规则：开发期单元测试作为临时本地文件，不提交到项目；工作流是否通过只以实机验证结果判断。

## 1 范围

一次调用对应一次新职位突发批次：

```text
前置检查 → 探测新职位通知 → 打开新职位列表
→ 依次读取职位卡片、打开详情、保存记录
→ 生成招呼 → 点击沟通 → 发送招呼 → 核验
→ 返回列表继续，直到目标完成、列表到底或安全停止
→ 关闭批次并报告
```

明确不做：

- 不逐职位做“是否投递”的 LLM 评估。参考实现里 `new_job` 模式没有这一步；推荐卡选择属于另一条推荐流程。
- 不扫描/回复未读 HR，不清理会话，不做定时或跨平台通用流程。
- 不内置固定招呼模板；招呼由用户或 LLM 生成，失败就不发送。
- 结果未知时不重试同一职位或同一批次。

## 2 参考实现的真实流程

| 参考位置 | 实际行为 |
|---|---|
| `job_search.runner._run_jobs` | 检查授权、冷却、额度、残留批次后调用 `jobs` 阶段 |
| `jobs.batch.run_job_stage` | `probe_new_job_notification`：只在消息列表只读查找“发布了新职位”；没有就 `skipped/no_notification` |
| `jobs.batch.run_batch` | 新建批次，循环读取职位列表；没有卡片时打开通知或兜底职位 Tab |
| `jobs.enroll.open_item_step` | 点击完整可见的职位卡片，打开详情并写入待采集记录 |
| `jobs.enroll.capture_step` | 保存 `jobs`、列表别名和职位发现；已沟通/已投递/等价职位会跳过 |
| `jobs.enroll.continue_step` | 重核详情身份，点击“继续沟通/立即沟通”，确认进入聊天后发送资源正文 |
| `jobs.batch_store.complete_job` | 沟通和发送确认后原子登记完成、更新批次计数；达到目标写冷却 |
| `jobs.batch._monitored_batch` | 安全停止时关闭批次；需要人工核对时保留活动批次，不盲关 |
| `jobs.copy.resource` | LLM 只负责生成并校验招呼/资源正文，不决定是否打开职位 |

关键结论：**没有“逐个职位评估是否合适”的步骤**。批次按列表顺序处理新职位，只有去重、已沟通、已投递、黑名单、身份不符、设备异常等分支会跳过或停止。

参考实现还在每完成 2 个职位后做一次只读未读角标检查，发现新未读就安全让位。该检查属于未读流程的交叉行为，本工作流暂不纳入；如需要，再单独加回并实机验证。

## 3 当前能力与缺口

| 能力 | 当前状态 | 影响 |
|---|---|---|
| D0–D3 设备接口 | 已实现，部分实机验证 | 可使用 |
| B0 导航/打开消息 | 已实现并只读冒烟 | 可使用 |
| B0 新职位通知入口 | 已实现通知探测、来源核验、列表内续跑和 `no_notification` 识别；仅离线检查 | 真实通知控件与入口跳转待实机验证 |
| B1 职位列表/详情 | 已实现并只读冒烟 | 可使用 |
| B2 开启沟通/发送 | 已实现详情/会话核对、已有会话确认、单次文本发送与新增消息核验；仅离线检查 | 真实输入法、控件及消息方向待实机验证 |
| 数据库 | 表结构可用 | 可直接记录 |
| LLM | 已接入现有 `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY`、`LLM_TIMEOUT_S` 的 OpenAI 兼容招呼生成 | 仅本机假 HTTP 服务检查；真实服务未调用 |

完整工作流代码已补齐上述缺口；代码与离线临时检查完成，仍须协调端独立验收并后续实机验证。

## 4 主流程

```mermaid
flowchart TD
    A[开始] --> B{设备/配置/额度/冷却}
    B -- 不通过 --> S[skipped<br/>不创建批次]
    B -- 通过 --> C[只读探测新职位通知]
    C -- 无通知 --> S2[skipped / no_notification]
    C -- 有通知 --> D[打开新职位列表]
    D --> E[读取当前视口卡片并登记发现]
    E --> F{还有未访问卡片?}
    F -- 否 --> R{滚动后列表变化?}
    R -- 是 --> E
    R -- 否 --> Z[关闭批次 / no_more_jobs]
    F -- 是 --> G[打开职位详情]
    G --> H[保存职位、别名、发现]
    H --> I{详情身份一致?}
    I -- 否 --> P[paused<br/>保留现场]
    I -- 是 --> J[生成招呼正文]
    J -- 失败 --> P
    J -- 成功 --> K[点击继续/立即沟通]
    K --> L{确认进入目标聊天?}
    L -- 否 --> P
    L -- 是 --> M[发送招呼]
    M --> N{发送结果核验}
    N -- 未知 --> P
    N -- 成功 --> O[登记完成并返回列表]
    O --> O2{达到批次目标?}
    O2 -- 是 --> Q[completed<br/>写冷却并关闭]
    O2 -- 否 --> E
    P --> T[保留批次现场<br/>不自动重试]
    S --> U[输出报告]
    S2 --> U
    Z --> U
    Q --> U
    T --> U
```

## 5 步骤合同

| 步骤 | 调用 | 成功依据 | 失败/停止 |
|---|---|---|---|
| 前置检查 | `get_state`、LLM 校验、冷却/额度查询、残留批次核对 | 设备 ready、配置有效、允许运行 | `skipped` 或 `paused` |
| 探测通知 | `open_messages` → 只读识别“发布了新职位” | 找到唯一通知 | 无通知 `skipped/no_notification` |
| 打开列表 | 点击通知进入新职位列表 | 到达职位列表并读到卡片 | 入口失效或页面不符 → `paused` |
| 读列表 | B1 `read_job_list` / `scroll_jobs("down")` | 返回当前视口 | 空列表、骨架、连续无变化分别处理 |
| 选卡片 | 跳过已访问、已存在、已沟通/已投递卡片 | 找到下一个可打开卡片 | 无可处理卡片 → 滚动或关闭 |
| 开详情 | B1 `open_job(ref)` | 详情身份与卡片一致 | 打不开/身份不符 → `paused` |
| 保存 | 写 `jobs`、`job_listing_aliases`、`job_discoveries` | 事务成功 | 写库失败 → `paused`，不继续点击 |
| 生成招呼 | `compose_greeting(job)` | 返回非空、符合用户约束的文本 | 失败/空文本 → `paused`，不开启沟通 |
| 开启沟通 | B2 `start_conversation(ref)` | 进入目标聊天，能看到“由你发起的沟通”、职位名、公司名 | 未确认 → `paused` |
| 发送招呼 | B2 `send_text(ref, greeting)` | 页面出现新增我方消息 | 结果未知 → `paused`，不重发 |
| 登记完成 | 写完成决定、更新批次计数 | 计数成功 | 失败 → `paused`，保留现场 |
| 返回列表 | `return_to("jobs")` | 看到职位卡片 | 回不到列表 → `paused` |
| 关闭批次 | 完成/安全停止时收尾 | 批次终态可核实 | 存在未核实动作时保留活动批次 |

## 6 批次状态与“关闭”

本工作流用一次 `operation_records` 运行作为批次记录，不新增 `batches`/`batch_jobs` 表：

| 状态 | 触发 | 是否写冷却 | 是否作废剩余名额 |
|---|---|---|---|
| `completed` | 完成数达到 `batch_size` | 是 | 否 |
| `closed` | `time_budget_reached`、`no_more_jobs` | 时间预算停止且已完成 >0 时是；列表到底不写 | 是 |
| `paused` | 身份不符、沟通/发送未知、设备异常、写库失败 | 否 | 否，保留现场 |
| `skipped` | 冷却中、额度耗尽、无通知、设备不可用或列表没有可沟通职位 | 否 | 不创建批次；有通知时仍会保存 `operation_records` 的 skipped 运行记录 |

- “关闭”指结束本次批次并作废剩余名额，不是关闭 BOSS 应用。
- 存在未发送确认、未核对沟通或未处理决定时，不关闭批次，返回 `paused`。
- 完成目标或有已完成职位时因时间预算关闭，按运行结束时刻冷却；列表到底、无通知、额度停止不写冷却。
- 每日额度按本机自然日统计已完成的沟通数。

## 7 数据记录

| 表 | 写入内容 |
|---|---|
| `jobs` | 职位标题、公司、薪资、地点、招聘者、JD 文本、详情完整度、来源、首次/最后发现 |
| `job_listing_aliases` | 列表卡片标题/公司到规范职位的别名 |
| `job_discoveries` | 每次运行发现，`(job_id, operation_id)` 去重 |
| `hr_conversations` | 沟通后的会话摘要，关联职位 |
| `hr_messages` | 会话开启时可见的消息观察和本轮核验发送的招呼分开记录；开启时观察不推断来源，本轮文本仅在新增我方消息核验后标记 `new_outbound_verified` |
| `workflow_decisions` | 每个职位的沟通/发送意图与结果：`pending` → `performed` / `unknown` |
| `operation_records` | 本次批次状态、完成数、错误和结束原因 |

- 打开职位前先写发现；点击沟通前先写 `pending` 决定，发送核验后再写结果。
- 沟通后页面可见的消息以 `conversation_start_message_observation` 保存，表示会话启动时观察到，不据此断言为批次前历史或平台自动招呼；本轮文本另以 `new_outbound_verified` 在发送后记录。
- 结果未知保留 `unknown`，下次运行先核对现场，不自动重发。
- trace 只写动作和设备调用关联，不写聊天正文。

## 8 额度、冷却与停止

| 参数 | 含义 |
|---|---|
| `batch_size` | 本批次目标完成职位数 |
| `daily_job_limit` | 本机自然日最多完成多少职位 |
| `cooldown_minutes` | 完成或安全停止后的冷却时长 |
| `max_seconds` | 本次运行总预算 |

已确认默认值：`BATCH_SIZE=5`、`DAILY_JOB_LIMIT=10`、`JOB_COOLDOWN_MINUTES=30`；CLI 总预算默认 600 秒，可由 `--max-seconds` 调整。每日额度按本机自然日成功完成数统计。

停止原因至少包括：

- `no_notification`：没有新职位通知，未创建批次；
- `no_more_jobs`：列表到底，关闭批次，不写冷却；
- `time_budget_reached`：时间预算耗尽，安全关闭；
- `daily_limit_reached`：额度耗尽，跳过；
- `needs_reconciliation`：存在未核对的沟通/预留；
- `needs_resource_share_review`：招呼发送结果未知；
- `identity_mismatch`：详情身份不符；
- `device_error`：设备断连、锁屏、多设备等。

## 9 结果与报告

单行 JSON 至少包含：

```json
{
  "operation_id": "32位小写十六进制",
  "workflow": "new_jobs",
  "status": "completed|skipped|paused|failed",
  "reason": "可选原因码",
  "jobs_seen": 0,
  "jobs_saved": 0,
  "duplicates_skipped": 0,
  "contacts_started": 0,
  "greetings_sent": 0,
  "input_method_results": [],
  "errors": [],
  "max_seconds": 600,
  "remaining_seconds": 0.0
}
```

- `jobs_saved` 只统计本次新插入成功的职位行；保存或采集成功不代表沟通完成。
- `contacts_started` 只统计确认进入目标聊天的沟通。
- `greetings_sent` 只统计页面出现新增我方消息的发送。
- `input_method_results` 分别报告发送、输入法准备与恢复状态。
- 不报告“HR 已读”“简历已投递”等页面无法证明的事实。

## 10 模块与接口

```text
workflows/
  boss/
    __init__.py
    new_jobs.py     本工作流：run_new_job_batch + 结果类型
  records.py        职位、别名、发现、决定、运行收尾
  llm.py            招呼生成；可选配置校验
  context.py        RunContext：SQLite连接、预算、operation_id、动作超时
```

```python
def run_new_job_batch(
    ctx: RunContext,
    actions: BossActions,
    *,
    compose_greeting: Callable[[JobDetail], str],
    keyboard_package: str,
    batch_size: int,
    daily_job_limit: int,
    cooldown_minutes: int,
) -> NewJobBatchResult:
    """导航到新职位列表，依次保存职位、开启沟通并发送招呼，最后关闭批次。"""
```

- `compose_greeting` 与 `keyboard_package` 必须显式传入；招呼生成失败不点击沟通，不回退固定模板。
- 总预算与 SQLite 连接保存在 `RunContext`；设备动作通过 `BossActions` 公共 facade。
- 旧的 `workflows/decision.py`、`handlers.py` 通用管线保留，未删除或替换。
- CLI 为 `python -m cli workflow new-jobs --serial SERIAL --format json [--max-seconds N]`；只读 `.env`，LLM 配置校验在创建设备对象和打开 SQLite 前完成，stdout 单行 JSON 不含正文/密钥。

## 11 实施状态与后续实机步骤

| 阶段 | 内容 | 实机验证 |
|---|---|---|
| P0 | B0 新职位通知探测/打开；列表读取、详情保存、去重、返回列表 | 离线检查完成；待实机检查 |
| P1 | B2 开启沟通、发送招呼、确认聊天和新增我方消息 | 离线检查完成；待实机检查 |
| P2 | 招呼生成与前置校验；组装 `run_new_job_batch` | 假 HTTP 检查完成；待实机检查 |
| P3 | 批次完成/关闭/额度冷却与单行报告 | 临时 SQLite/假动作完整检查完成；待协调端独立验收 |

当前各项只代表代码与临时检查完成，不代表工作流通过。后续需协调端独立验收，随后由用户按约定进行实机核验。

## 12 验证

开发期临时检查位于 ignored 本机路径，不作为项目测试提交。可复跑命令：

```powershell
python -m unittest data.tmp_checks.test_boss_new_jobs_offline -v
```

检查文件：`data/tmp_checks/test_boss_new_jobs_offline.py`。现有动作/设备回归用例位于项目既有测试文件中；不新增项目工作流测试文件。

- 无通知、通知失效、列表骨架、连续无变化、到底；
- 已存在/已沟通/已投递/别名卡片跳过；
- 详情身份不符、写库失败、返回列表失败；
- 招呼生成失败不点击沟通；
- 沟通未确认、发送未知时停止且不重试；
- 额度/冷却边界、批次关闭与冷却写入。
- LLM 假 HTTP 成功/错误与 CLI `--help`、LLM 缺失时不构建设备。

实机通过标准：

1. 无通知 → `skipped/no_notification`，不创建批次。
2. 有通知 → 进入新职位列表，读到至少 3 个职位。
3. 每个新职位按顺序打开、保存，重复职位不重复沟通。
4. 招呼发送后能在页面找到新增我方消息。
5. 达到目标 → 批次完成并写冷却；列表到底 → 关闭批次。
6. 沟通/发送未知 → `paused`，保留现场，不重试、不换下一条。

实机验证尚未执行；当前用户已授权后续实机验证流程，但本任务不操作手机、不运行真实 ADB、不调用真实 LLM 或发送消息。离线/mock 全绿不算工作流通过。

## 13 已确认配置与当前结论

配置默认值为 `5 / 10 / 30`；招呼由现有 LLM 配置生成，不做逐职位适配度评估，不回退固定话术；入口仅接受真实 `new_notice`，不将推荐列表当作新职位；旧通用管线保留。

临时完整检查通过情况及精确命令记在交付报告中。实机验证未执行，因此不声称工作流通过；后续实机需确认通知入口、职位身份、已有会话提示、输入法切换/恢复、发送后新增我方消息和列表返回。
